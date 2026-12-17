# -*- coding: utf-8 -*-
"""``xadmin package build / verify`` 单测：确定性归档、排除项、篡改检测与 Ed25519 签名。"""

import hashlib
import io
import json
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.management import call_command

VALID_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-demo",
    "name": "Acme Demo",
    "version": "0.1.0",
    "kind": "third-party",
    "backend": {"apps": ["acme_demo"]},
}

EXPECTED_ARCHIVE_FILES = [
    "checksums.txt",
    "files/app.py",
    "files/seeds/menu.json",
    "files/xadmin.json",
    "manifest.json",
    "sbom.json",
]


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _make_package(root, manifest=None):
    """构造含缓存/版本库/构建目录样例文件的包目录。"""

    root.mkdir(parents=True, exist_ok=True)
    payload = VALID_MANIFEST if manifest is None else manifest
    (root / "xadmin.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (root / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "seeds").mkdir(exist_ok=True)
    (root / "seeds" / "menu.json").write_text("{}", encoding="utf-8")
    (root / "__pycache__").mkdir(exist_ok=True)
    (root / "__pycache__" / "app.pyc").write_bytes(b"cache")
    (root / "legacy.pyc").write_bytes(b"cache")
    (root / "legacy.pyo").write_bytes(b"cache")
    (root / ".git").mkdir(exist_ok=True)
    (root / ".git" / "config").write_text("git", encoding="utf-8")
    (root / ".DS_Store").write_bytes(b"ds")
    (root / "node_modules").mkdir(exist_ok=True)
    (root / "node_modules" / "pkg.js").write_text("x", encoding="utf-8")
    return root


def _rewrite_zip(source, target, mutate):
    """读取 zip 全部条目、按回调修改后写回新文件（用于篡改场景）。"""

    with zipfile.ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    mutate(entries)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])
    return target


def _write_keypair(root, prefix="key"):
    private = Ed25519PrivateKey.generate()
    private_raw = private.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    public_raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    private_pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    paths = {
        "private_raw": root / f"{prefix}.raw.priv",
        "public_raw": root / f"{prefix}.raw.pub",
        "private_pem": root / f"{prefix}.pem.priv",
        "public_pem": root / f"{prefix}.pem.pub",
    }
    paths["private_raw"].write_bytes(private_raw)
    paths["public_raw"].write_bytes(public_raw)
    paths["private_pem"].write_bytes(private_pem)
    paths["public_pem"].write_bytes(public_pem)
    return paths


def test_build_json_archive_layout_and_determinism(tmp_path):
    package = _make_package(tmp_path / "pkg")
    first = tmp_path / "first.xadminpkg"
    second = tmp_path / "second.xadminpkg"

    code, stdout, _stderr = _run("package", "build", str(package), "--output", str(first), "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {
        "ok",
        "package_id",
        "version",
        "output",
        "files",
        "checksum",
        "signature",
        "problems",
    }
    assert payload["ok"] is True
    assert payload["package_id"] == "acme-demo"
    assert payload["version"] == "0.1.0"
    assert payload["output"] == str(first)
    assert payload["files"] == 3
    assert payload["signature"] == "none"
    assert payload["problems"] == []

    with zipfile.ZipFile(first) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        assert names == sorted(names) == EXPECTED_ARCHIVE_FILES
        for info in infos:
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.compress_type == zipfile.ZIP_DEFLATED
        manifest_data = json.loads(archive.read("manifest.json").decode("utf-8"))
        assert manifest_data["id"] == "acme-demo"
        assert manifest_data["backend"]["apps"] == ["acme_demo"]
        sbom = json.loads(archive.read("sbom.json").decode("utf-8"))
        assert sbom["schemaVersion"] == 1
        assert sbom["package"] == {"id": "acme-demo", "version": "0.1.0"}
        assert [item["path"] for item in sbom["files"]] == [
            "files/app.py",
            "files/seeds/menu.json",
            "files/xadmin.json",
        ]
        app_data = archive.read("files/app.py")
        assert sbom["files"][0]["sha256"] == hashlib.sha256(app_data).hexdigest()
        assert sbom["files"][0]["size"] == len(app_data)
        checksums = archive.read("checksums.txt").decode("utf-8")
        checksum_lines = checksums.strip().splitlines()
        assert [line.split("  ", 1)[1] for line in checksum_lines] == [
            "files/app.py",
            "files/seeds/menu.json",
            "files/xadmin.json",
            "manifest.json",
            "sbom.json",
        ]
        assert payload["checksum"] == hashlib.sha256(archive.read("checksums.txt")).hexdigest()

    code, stdout, _stderr = _run("package", "build", str(package), "--output", str(second), "--json")
    assert code == 0
    assert first.read_bytes() == second.read_bytes()
    assert hashlib.sha256(first.read_bytes()).hexdigest() == hashlib.sha256(second.read_bytes()).hexdigest()


def test_build_refuses_existing_output_and_force_overwrites(tmp_path):
    package = _make_package(tmp_path / "pkg")
    output = tmp_path / "demo.xadminpkg"

    code, stdout, _stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 0
    original = output.read_bytes()

    code, stdout, stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["output"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-404"
    assert output.read_bytes() == original
    assert "XADM-PKG-404" in stderr

    code, stdout, _stderr = _run("package", "build", str(package), "--output", str(output), "--force", "--json")
    assert code == 0
    assert json.loads(stdout)["output"] == str(output)
    assert output.read_bytes() == original


def test_verify_unsigned_archive_json_and_human(tmp_path):
    package = _make_package(tmp_path / "pkg")
    output = tmp_path / "demo.xadminpkg"
    _run("package", "build", str(package), "--output", str(output), "--json")

    code, stdout, _stderr = _run("package", "verify", str(output), "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert set(payload) == {
        "ok",
        "package_id",
        "version",
        "files",
        "checksums_ok",
        "signature",
        "signature_ok",
        "problems",
    }
    assert payload == {
        "ok": True,
        "package_id": "acme-demo",
        "version": "0.1.0",
        "files": 3,
        "checksums_ok": True,
        "signature": "none",
        "signature_ok": None,
        "problems": [],
    }

    code, stdout, _stderr = _run("package", "verify", str(output))
    assert code == 0
    assert "acme-demo" in stdout
    assert "0.1.0" in stdout
    assert "文件数：3" in stdout
    assert "校验和：一致" in stdout
    assert "签名：无" in stdout


def test_verify_rejects_tampered_content_checksums_and_extra_file(tmp_path):
    package = _make_package(tmp_path / "pkg")
    output = tmp_path / "demo.xadminpkg"
    _run("package", "build", str(package), "--output", str(output), "--json")

    tampered_content = _rewrite_zip(
        output,
        tmp_path / "content.xadminpkg",
        lambda entries: entries.__setitem__("files/app.py", b"print('tampered')\n"),
    )
    code, stdout, _stderr = _run("package", "verify", str(tampered_content), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["checksums_ok"] is False
    assert {item["code"] for item in payload["problems"]} == {"XADM-PKG-402"}

    def _tamper_checksum(entries):
        lines = entries["checksums.txt"].decode("utf-8").splitlines()
        digest, path = lines[0].split("  ", 1)
        lines[0] = f"{'0' * 64}  {path}"
        entries["checksums.txt"] = ("\n".join(lines) + "\n").encode("utf-8")

    tampered_checksum = _rewrite_zip(output, tmp_path / "checksums.xadminpkg", _tamper_checksum)
    code, stdout, _stderr = _run("package", "verify", str(tampered_checksum), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["checksums_ok"] is False
    assert "XADM-PKG-402" in {item["code"] for item in payload["problems"]}

    extra = _rewrite_zip(
        output,
        tmp_path / "extra.xadminpkg",
        lambda entries: entries.__setitem__("files/evil.py", b"evil"),
    )
    code, stdout, stderr = _run("package", "verify", str(extra), "--json")
    assert code == 1
    payload = json.loads(stdout)
    messages = " ".join(item["message"] for item in payload["problems"])
    assert "未登记文件" in messages
    assert "XADM-PKG-402" in stderr


def test_ed25519_sign_and_verify_keys(tmp_path):
    package = _make_package(tmp_path / "pkg")
    keys = _write_keypair(tmp_path)
    other_keys = _write_keypair(tmp_path, prefix="other")
    signed = tmp_path / "signed.xadminpkg"

    code, stdout, _stderr = _run(
        "package",
        "build",
        str(package),
        "--output",
        str(signed),
        "--sign-key",
        str(keys["private_raw"]),
        "--json",
    )
    assert code == 0
    payload = json.loads(stdout)
    assert payload["signature"] == "ed25519"
    assert payload["ok"] is True

    code, stdout, _stderr = _run("package", "verify", str(signed), "--key", str(keys["public_raw"]), "--json")
    assert code == 0
    verified = json.loads(stdout)
    assert verified["ok"] is True
    assert verified["signature"] == "ed25519"
    assert verified["signature_ok"] is True

    code, stdout, stderr = _run("package", "verify", str(signed), "--key", str(other_keys["public_raw"]), "--json")
    assert code == 1
    verified = json.loads(stdout)
    assert verified["ok"] is False
    assert verified["signature"] == "ed25519"
    assert verified["signature_ok"] is False
    assert verified["problems"][0]["code"] == "XADM-PKG-403"
    assert "XADM-PKG-403" in stderr

    code, stdout, _stderr = _run("package", "verify", str(signed), "--json")
    assert code == 1
    verified = json.loads(stdout)
    assert verified["signature_ok"] is False
    assert verified["problems"][0]["code"] == "XADM-PKG-403"

    pem_signed = tmp_path / "signed-pem.xadminpkg"
    code, stdout, _stderr = _run(
        "package",
        "build",
        str(package),
        "--output",
        str(pem_signed),
        "--sign-key",
        str(keys["private_pem"]),
        "--json",
    )
    assert code == 0
    assert json.loads(stdout)["signature"] == "ed25519"
    code, stdout, _stderr = _run("package", "verify", str(pem_signed), "--key", str(keys["public_pem"]), "--json")
    assert code == 0
    assert json.loads(stdout)["signature_ok"] is True


def test_bad_sign_key_reports_403(tmp_path):
    package = _make_package(tmp_path / "pkg")
    bad_key = tmp_path / "bad.key"
    bad_key.write_bytes(b"not-a-valid-key")
    output = tmp_path / "demo.xadminpkg"

    code, stdout, _stderr = _run(
        "package",
        "build",
        str(package),
        "--output",
        str(output),
        "--sign-key",
        str(bad_key),
        "--json",
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-403"
    assert not output.exists()

    missing_key = tmp_path / "missing.key"
    code, stdout, _stderr = _run(
        "package",
        "build",
        str(package),
        "--output",
        str(output),
        "--sign-key",
        str(missing_key),
        "--json",
    )
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-403"


def test_signed_archive_tamper_detection(tmp_path):
    package = _make_package(tmp_path / "pkg")
    keys = _write_keypair(tmp_path)
    signed = tmp_path / "signed.xadminpkg"

    code, _stdout, _stderr = _run(
        "package", "build", str(package), "--output", str(signed), "--sign-key", str(keys["private_raw"]), "--json"
    )
    assert code == 0

    tampered_file = _rewrite_zip(
        signed, tmp_path / "tampered-file.xadminpkg", lambda entries: entries.__setitem__("files/app.py", b"evil\n")
    )
    code, stdout, _stderr = _run("package", "verify", str(tampered_file), "--key", str(keys["public_raw"]), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["signature_ok"] is True
    assert "XADM-PKG-402" in {item["code"] for item in payload["problems"]}

    def tamper_signature(entries):
        entries["signature.ed25519"] = b"AAAA" + entries["signature.ed25519"][4:]

    tampered_sig = _rewrite_zip(signed, tmp_path / "tampered-sig.xadminpkg", tamper_signature)
    code, stdout, _stderr = _run("package", "verify", str(tampered_sig), "--key", str(keys["public_raw"]), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["signature_ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-403"


def test_bad_manifest_and_missing_input_codes(tmp_path):
    output = tmp_path / "demo.xadminpkg"

    code, stdout, _stderr = _run("package", "build", str(tmp_path / "missing"), "--output", str(output), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-101"
    assert not output.exists()

    bad_json = tmp_path / "bad-json"
    bad_json.mkdir()
    (bad_json / "xadmin.json").write_text("{not json", encoding="utf-8")
    code, stdout, _stderr = _run("package", "build", str(bad_json), "--output", str(output), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-101"

    unknown_field = _make_package(tmp_path / "unknown", {**VALID_MANIFEST, "unexpected": True})
    code, stdout, _stderr = _run("package", "build", str(unknown_field), "--output", str(output), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-102"

    bad_id = _make_package(tmp_path / "bad-id", {**VALID_MANIFEST, "id": "BadId"})
    code, stdout, _stderr = _run("package", "build", str(bad_id), "--output", str(output), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-103"
    assert not output.exists()


def test_build_human_summary_and_write_failure(tmp_path):
    package = _make_package(tmp_path / "pkg")
    output = tmp_path / "demo.xadminpkg"

    code, stdout, _stderr = _run("package", "build", str(package), "--output", str(output))
    assert code == 0
    assert "acme-demo" in stdout
    assert "0.1.0" in stdout
    assert "文件数：3" in stdout
    assert "签名：none" in stdout
    assert str(output) in stdout

    code, stdout, stderr = _run(
        "package", "build", str(package), "--output", str(tmp_path / "absent" / "demo.xadminpkg"), "--json"
    )
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-001"
    assert "XADM-PKG-001" in stderr
