# -*- coding: utf-8 -*-
"""``xadmin package build / verify`` 单测：确定性归档、排除项、篡改检测与 Ed25519 签名。"""

import hashlib
import io
import json
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.management import call_command

from common.core.package import load_package_manifest
from devtools.services.xadmin_cli.package_archive import build_archive, verify_archive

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


FRONTEND_ASSETS = {
    "entry.js": b"export default {};",
    "styles.css": b".acme { color: red; }",
    "locales/zh-CN.json": b'{"title": "Acme"}',
}


def _make_frontend(root, manifest=None):
    """构造最小合法前端 runtime 扩展构建产物。"""

    root.mkdir(parents=True, exist_ok=True)
    for rel, data in FRONTEND_ASSETS.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    if manifest is None:
        manifest = {
            "schemaVersion": 1,
            "id": "acme-demo",
            "name": "Acme Demo",
            "version": "1.0.0",
            "entry": "entry.js",
            "styles": ["styles.css"],
            "locales": {"zh-CN": "locales/zh-CN.json"},
            "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in FRONTEND_ASSETS.items()},
        }
    (root / "xadmin.extension.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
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
        "frontend",
        "frontend_files",
        "checksum",
        "signature",
        "audit",
        "warnings",
        "problems",
    }
    assert payload["warnings"] == []
    assert payload["ok"] is True
    assert payload["package_id"] == "acme-demo"
    assert payload["version"] == "0.1.0"
    assert payload["output"] == str(first)
    assert payload["files"] == 3
    assert payload["frontend"] is False
    assert payload["frontend_files"] == 0
    assert payload["signature"] == "none"
    assert payload["audit"] == {"status": "skipped", "tools": [], "findings": []}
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
        assert sbom["dependencies"] == []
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


def test_build_sbom_includes_stable_dependency_inventory(tmp_path):
    package = _make_package(tmp_path / "pkg")
    (package / "pyproject.toml").write_text(
        "[project]\n"
        'name = "acme-demo"\n'
        'dependencies = ["django>=6.0", "requests[socks]>=2.0; python_version >= \\"3.11\\""]\n'
        "[project.optional-dependencies]\n"
        'dev = ["pytest>=9"]\n',
        encoding="utf-8",
    )
    (package / "package.json").write_text(
        json.dumps(
            {
                "dependencies": {"vue": "^3.5.0"},
                "peerDependencies": {"vue": "^3.5.0"},
                "optionalDependencies": {"fsevents": "^2.3.0"},
            }
        ),
        encoding="utf-8",
    )
    first = tmp_path / "first.xadminpkg"
    second = tmp_path / "second.xadminpkg"
    code, _stdout, stderr = _run("package", "build", str(package), "--output", str(first), "--json")
    assert code == 0, stderr
    with zipfile.ZipFile(first) as archive:
        sbom = json.loads(archive.read("sbom.json").decode("utf-8"))
    dependencies = sbom["dependencies"]
    assert {
        "ecosystem": "python",
        "name": "django",
        "version": "",
        "requirement": "django>=6.0",
        "source": "pyproject.toml",
        "resolved": False,
    } in dependencies
    assert any(item["name"] == "requests" and item["ecosystem"] == "python" for item in dependencies)
    assert any(item["name"] == "pytest" for item in dependencies)
    npm_entries = [item for item in dependencies if item["ecosystem"] == "npm"]
    assert npm_entries == [
        {
            "ecosystem": "npm",
            "name": "fsevents",
            "version": "",
            "requirement": "^2.3.0",
            "source": "package.json",
            "resolved": False,
        },
        {
            "ecosystem": "npm",
            "name": "vue",
            "version": "",
            "requirement": "^3.5.0",
            "source": "package.json",
            "resolved": False,
        },
    ]
    assert dependencies == sorted(
        dependencies,
        key=lambda item: (item["ecosystem"], item["name"], item["version"], item["requirement"], item["source"]),
    )
    assert sbom["audit"] == {"status": "skipped", "tools": [], "findings": []}

    code, _stdout, stderr = _run("package", "build", str(package), "--output", str(second), "--json")
    assert code == 0, stderr
    assert first.read_bytes() == second.read_bytes()
    code, _stdout, stderr = _run("package", "verify", str(first), "--json")
    assert code == 0, stderr


def test_build_sbom_ignores_malformed_dependency_manifests(tmp_path):
    package = _make_package(tmp_path / "pkg")
    (package / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    (package / "package.json").write_text("{bad json", encoding="utf-8")
    output = tmp_path / "demo.xadminpkg"
    code, _stdout, stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 0, stderr
    with zipfile.ZipFile(output) as archive:
        sbom = json.loads(archive.read("sbom.json").decode("utf-8"))
    assert sbom["dependencies"] == []
    code, _stdout, stderr = _run("package", "verify", str(output), "--json")
    assert code == 0, stderr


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
    assert payload["problems"][0]["code"] == "XADM-PKG-421"
    assert "--force" in payload["problems"][0]["message"]
    assert output.read_bytes() == original
    assert "XADM-PKG-421" in stderr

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
        "frontend_files",
        "checksums_ok",
        "signature",
        "signature_ok",
        "signer_key_id",
        "problems",
    }
    assert payload == {
        "ok": True,
        "package_id": "acme-demo",
        "version": "0.1.0",
        "files": 3,
        "frontend_files": 0,
        "checksums_ok": True,
        "signature": "none",
        "signature_ok": None,
        "signer_key_id": None,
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


def test_build_with_frontend_dir_includes_frontend_entries(tmp_path):
    package = _make_package(tmp_path / "pkg")
    frontend = _make_frontend(tmp_path / "frontend-build")
    output = tmp_path / "unified.xadminpkg"
    second = tmp_path / "unified-second.xadminpkg"

    code, stdout, stderr = _run(
        "package", "build", str(package), "--output", str(output), "--frontend-dir", str(frontend), "--json"
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["files"] == 3
    assert payload["frontend"] is True
    assert payload["frontend_files"] == 4

    with zipfile.ZipFile(output) as archive:
        names = sorted(archive.namelist())
        expected_frontend = [
            "frontend/entry.js",
            "frontend/locales/zh-CN.json",
            "frontend/styles.css",
            "frontend/xadmin.extension.json",
        ]
        assert [name for name in names if name.startswith("frontend/")] == expected_frontend
        checksums = archive.read("checksums.txt").decode("utf-8")
        recorded = [line.split("  ", 1)[1] for line in checksums.strip().splitlines()]
        assert set(expected_frontend) <= set(recorded)
        sbom = json.loads(archive.read("sbom.json").decode("utf-8"))
        sbom_paths = [item["path"] for item in sbom["files"]]
        assert set(expected_frontend) <= set(sbom_paths)
        assert archive.read("frontend/entry.js") == FRONTEND_ASSETS["entry.js"]
        entry_item = next(item for item in sbom["files"] if item["path"] == "frontend/entry.js")
        assert entry_item["sha256"] == hashlib.sha256(FRONTEND_ASSETS["entry.js"]).hexdigest()
        assert entry_item["size"] == len(FRONTEND_ASSETS["entry.js"])
        assert archive.read("frontend/xadmin.extension.json") == (frontend / "xadmin.extension.json").read_bytes()

    verified = verify_archive(output, policy="allow-unsigned")
    assert verified.problems == ()
    assert verified.checksums_ok is True
    assert verified.files == 3
    assert verified.frontend_files == 4

    code, stdout, _stderr = _run("package", "verify", str(output), "--json")
    assert code == 0
    assert json.loads(stdout)["ok"] is True

    manifest = load_package_manifest(package)
    direct, problems = build_archive(manifest, frontend_dir=frontend)
    assert problems == [] and direct is not None
    assert direct.files == 3
    assert direct.frontend is True
    assert direct.frontend_files == 4

    code, _stdout, stderr = _run(
        "package", "build", str(package), "--output", str(second), "--frontend-dir", str(frontend), "--json"
    )
    assert code == 0, stderr
    assert output.read_bytes() == second.read_bytes()


def test_build_frontend_dir_invalid_reports_401(tmp_path):
    package = _make_package(tmp_path / "pkg")
    output = tmp_path / "demo.xadminpkg"

    code, stdout, _stderr = _run(
        "package",
        "build",
        str(package),
        "--output",
        str(output),
        "--frontend-dir",
        str(tmp_path / "missing-frontend"),
        "--json",
    )
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-401"
    assert not output.exists()

    no_manifest = tmp_path / "no-manifest"
    no_manifest.mkdir()
    (no_manifest / "entry.js").write_text("x", encoding="utf-8")
    code, stdout, _stderr = _run(
        "package", "build", str(package), "--output", str(output), "--frontend-dir", str(no_manifest), "--json"
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-401"
    assert "xadmin.extension.json" in payload["problems"][0]["message"]
    assert not output.exists()


def test_build_frontend_skips_symlinks_hidden_and_excluded(tmp_path):
    package = _make_package(tmp_path / "pkg")
    frontend = _make_frontend(tmp_path / "frontend-build")
    outside = tmp_path / "outside.js"
    outside.write_text("outside", encoding="utf-8")
    (frontend / "link.js").symlink_to(outside)
    (frontend / ".hidden").write_text("hidden", encoding="utf-8")
    (frontend / ".cache").mkdir()
    (frontend / ".cache" / "data.json").write_text("{}", encoding="utf-8")
    (frontend / "__pycache__").mkdir()
    (frontend / "__pycache__" / "entry.pyc").write_bytes(b"cache")
    (frontend / "node_modules").mkdir()
    (frontend / "node_modules" / "pkg.js").write_text("x", encoding="utf-8")
    (frontend / ".DS_Store").write_bytes(b"ds")
    output = tmp_path / "skipped.xadminpkg"

    code, stdout, stderr = _run(
        "package", "build", str(package), "--output", str(output), "--frontend-dir", str(frontend), "--json"
    )
    assert code == 0, stderr
    assert json.loads(stdout)["frontend_files"] == 4
    with zipfile.ZipFile(output) as archive:
        frontend_names = [name for name in archive.namelist() if name.startswith("frontend/")]
    assert frontend_names == [
        "frontend/entry.js",
        "frontend/locales/zh-CN.json",
        "frontend/styles.css",
        "frontend/xadmin.extension.json",
    ]
    assert verify_archive(output, policy="allow-unsigned").problems == ()


def test_verify_rejects_tampered_frontend_entry(tmp_path):
    package = _make_package(tmp_path / "pkg")
    frontend = _make_frontend(tmp_path / "frontend-build")
    output = tmp_path / "unified.xadminpkg"
    code, _stdout, stderr = _run(
        "package", "build", str(package), "--output", str(output), "--frontend-dir", str(frontend), "--json"
    )
    assert code == 0, stderr

    tampered = _rewrite_zip(
        output,
        tmp_path / "tampered.xadminpkg",
        lambda entries: entries.__setitem__("frontend/entry.js", b"export default {evil: true};"),
    )
    verified = verify_archive(tampered, policy="allow-unsigned")
    assert verified.checksums_ok is False
    codes = {item.code for item in verified.problems}
    assert "XADM-PKG-402" in codes
    assert any("frontend/entry.js" in item.message for item in verified.problems)

    code, stdout, _stderr = _run("package", "verify", str(tampered), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert "XADM-PKG-402" in {item["code"] for item in payload["problems"]}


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


def test_sbom_prefers_lockfiles_over_declared_dependencies(tmp_path):
    from devtools.services.xadmin_cli.package_sbom import collect_dependency_sbom

    root = tmp_path / "pkg"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "acme-demo"\ndependencies = ["django>=6.0"]\n', encoding="utf-8"
    )
    (root / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "acme-demo"\nversion = "0.1.0"\n\n'
        '[[package]]\nname = "django"\nversion = "6.0.1"\n\n'
        '[[package]]\nname = "requests"\nversion = "2.32.3"\n',
        encoding="utf-8",
    )
    (root / "package.json").write_text(
        json.dumps({"name": "acme-demo", "dependencies": {"vue": "^3.5.0"}}), encoding="utf-8"
    )
    (root / "pnpm-lock.yaml").write_text(
        "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n      vue:\n"
        "        specifier: ^3.5.0\n        version: 3.5.13\n"
        "packages:\n  /vue@3.5.13:\n    resolution: {integrity: sha512-x}\n"
        "  /@scope/pkg@1.2.3:\n    resolution: {integrity: sha512-y}\n",
        encoding="utf-8",
    )

    entries = collect_dependency_sbom(root)
    python_entries = [item for item in entries if item["ecosystem"] == "python"]
    assert python_entries == [
        {
            "ecosystem": "python",
            "name": "django",
            "version": "6.0.1",
            "requirement": "==6.0.1",
            "source": "uv.lock",
            "resolved": True,
        },
        {
            "ecosystem": "python",
            "name": "requests",
            "version": "2.32.3",
            "requirement": "==2.32.3",
            "source": "uv.lock",
            "resolved": True,
        },
    ]
    npm_entries = [item for item in entries if item["ecosystem"] == "npm"]
    assert {(item["name"], item["version"], item["source"], item["resolved"]) for item in npm_entries} == {
        ("vue", "3.5.13", "pnpm-lock.yaml", True),
        ("@scope/pkg", "1.2.3", "pnpm-lock.yaml", True),
    }
    vue = next(item for item in npm_entries if item["name"] == "vue")
    assert vue["requirement"] == "^3.5.0"


def test_sbom_parses_package_lock_json_and_falls_back(tmp_path):
    from devtools.services.xadmin_cli.package_sbom import collect_dependency_sbom

    root = tmp_path / "pkg"
    root.mkdir()
    (root / "package.json").write_text(json.dumps({"dependencies": {"vue": "^3.5.0"}}), encoding="utf-8")
    (root / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "acme-demo", "version": "0.1.0"},
                    "node_modules/vue": {"version": "3.5.13"},
                    "node_modules/@scope/pkg": {"version": "1.2.3"},
                },
            }
        ),
        encoding="utf-8",
    )
    assert collect_dependency_sbom(root) == [
        {
            "ecosystem": "npm",
            "name": "@scope/pkg",
            "version": "1.2.3",
            "requirement": "==1.2.3",
            "source": "package-lock.json",
            "resolved": True,
        },
        {
            "ecosystem": "npm",
            "name": "vue",
            "version": "3.5.13",
            "requirement": "==3.5.13",
            "source": "package-lock.json",
            "resolved": True,
        },
    ]

    fallback = tmp_path / "fallback"
    fallback.mkdir()
    (fallback / "pyproject.toml").write_text(
        '[project]\nname = "acme"\ndependencies = ["django>=6.0"]\n', encoding="utf-8"
    )
    assert collect_dependency_sbom(fallback) == [
        {
            "ecosystem": "python",
            "name": "django",
            "version": "",
            "requirement": "django>=6.0",
            "source": "pyproject.toml",
            "resolved": False,
        }
    ]


def test_dependency_audit_disabled_and_no_tools_are_skipped(tmp_path, monkeypatch):
    from devtools.services.xadmin_cli import package_sbom

    monkeypatch.delenv("XADMIN_PACKAGE_AUDIT", raising=False)
    assert package_sbom.run_dependency_audit(tmp_path) == {"status": "skipped", "tools": [], "findings": []}
    monkeypatch.setenv("XADMIN_PACKAGE_AUDIT", "1")
    monkeypatch.setattr(package_sbom.shutil, "which", lambda name: f"/usr/bin/{name}")
    # 无声明依赖：明确 skipped（不拿宿主解释器环境去审计）
    assert package_sbom.run_dependency_audit(tmp_path) == {
        "status": "skipped",
        "tools": [],
        "findings": [],
        "reason": "no-declared-dependencies",
    }
    monkeypatch.setattr(package_sbom.shutil, "which", lambda name: None)
    assert package_sbom.run_dependency_audit(tmp_path) == {
        "status": "skipped",
        "tools": [],
        "findings": [],
        "reason": "no-declared-dependencies",
    }


def test_dependency_audit_reports_vulnerable_and_parse_failures(tmp_path, monkeypatch):
    from pathlib import Path

    from devtools.services.xadmin_cli import package_sbom

    monkeypatch.setenv("XADMIN_PACKAGE_AUDIT", "true")
    monkeypatch.setattr(package_sbom.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls: list[list[str]] = []
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "acme-demo"\ndependencies = ["django>=6.0", "requests>=2"]\n',
        encoding="utf-8",
    )

    def fake_run(command, root):
        calls.append(list(command))
        if command[0] == "pip-audit":
            assert command[:4] == ["pip-audit", "-f", "json", "-r"]
            requirements = Path(command[4]).read_text(encoding="utf-8")
            assert "django>=6.0" in requirements and "requests>=2" in requirements
            return "ok", {
                "dependencies": [{"name": "django", "version": "6.0.0", "vulns": [{"id": "CVE-1", "description": "x"}]}]
            }
        return "ok", {"vulnerabilities": {"vue": {"severity": "high", "range": "<3.5"}}}

    monkeypatch.setattr(package_sbom, "_run_audit_command", fake_run)
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    result = package_sbom.run_dependency_audit(tmp_path)
    assert result["status"] == "vulnerable"
    assert result["tools"] == ["pip-audit", "npm"]
    assert {item["id"] for item in result["findings"]} == {"CVE-1", "high"}
    assert calls[0][:4] == ["pip-audit", "-f", "json", "-r"]
    assert calls[1] == ["npm", "audit", "--json", "--omit=dev"]
    # 临时 requirements 文件结束后清理，不落进包目录 / 临时区
    assert not Path(calls[0][4]).exists()

    monkeypatch.setattr(package_sbom, "_run_audit_command", lambda command, root: ("skipped", None))
    assert package_sbom.run_dependency_audit(tmp_path) == {
        "status": "skipped",
        "tools": ["pip-audit", "npm"],
        "findings": [],
    }


def test_build_audit_vulnerable_is_recorded_and_strict_blocks(tmp_path, monkeypatch):
    from devtools.services.xadmin_cli import package_archive

    package = _make_package(tmp_path / "pkg")
    audit_payload = {
        "status": "vulnerable",
        "tools": ["pip-audit"],
        "findings": [{"tool": "pip-audit", "name": "django", "version": "6.0.0", "id": "CVE-1", "detail": "x"}],
    }
    monkeypatch.setattr(package_archive, "run_dependency_audit", lambda root, enabled=None: audit_payload)
    monkeypatch.setenv("XADMIN_PACKAGE_AUDIT_STRICT", "1")
    output = tmp_path / "blocked.xadminpkg"

    code, stdout, _stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-405"
    assert "依赖漏洞扫描发现 1 项漏洞" in payload["problems"][0]["message"]
    assert not output.exists()

    monkeypatch.delenv("XADMIN_PACKAGE_AUDIT_STRICT", raising=False)
    code, stdout, stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["audit"] == audit_payload
    with zipfile.ZipFile(output) as archive:
        sbom = json.loads(archive.read("sbom.json").decode("utf-8"))
    assert sbom["audit"] == audit_payload


def test_build_rejects_host_and_sdk_incompatible_package(tmp_path):
    host_pkg = _make_package(tmp_path / "host-bad", {**VALID_MANIFEST, "host": ">=9,<10"})
    output = tmp_path / "host-bad.xadminpkg"
    code, stdout, stderr = _run("package", "build", str(host_pkg), "--output", str(output), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-206"
    assert "XADM-PKG-206" in stderr
    assert not output.exists()

    sdk_pkg = _make_package(tmp_path / "sdk-bad", {**VALID_MANIFEST, "sdk": {"backend": ">=9,<10"}})
    code, stdout, _stderr = _run("package", "build", str(sdk_pkg), "--output", str(output), "--json")
    assert code == 1
    assert any(problem["code"] == "XADM-PKG-206" for problem in json.loads(stdout)["problems"])
    assert not output.exists()


def test_verify_host_version_option_checks_compatibility(tmp_path):
    from packaging.version import Version

    from common.core.package import host_version

    release = Version(host_version()).release
    host = (
        f">={release[0]}.{release[1]},<{release[0] + 1}" if len(release) >= 2 else f">={release[0]},<{release[0] + 1}"
    )
    package = _make_package(tmp_path / "pkg", {**VALID_MANIFEST, "host": host})
    output = tmp_path / "demo.xadminpkg"
    code, _stdout, stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 0, stderr

    code, _stdout, _stderr = _run("package", "verify", str(output), "--json")
    assert code == 0
    code, _stdout, _stderr = _run(
        "package", "verify", str(output), "--host-version", f"{release[0]}.{release[1]}", "--json"
    )
    assert code == 0

    future = f"{release[0] + 1}.0.0"
    code, stdout, stderr = _run("package", "verify", str(output), "--host-version", future, "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert any(problem["code"] == "XADM-PKG-206" for problem in payload["problems"])
    assert "XADM-PKG-206" in stderr


def test_archive_ignore_defaults_and_xadminignore(tmp_path):
    package = _make_package(tmp_path / "pkg")
    excluded = {
        ".venv/lib/site.py": "x",
        "venv/lib/site.py": "x",
        "dist/bundle.js": "x",
        "build/out.js": "x",
        "acme.egg-info/PKG-INFO": "x",
        ".pytest_cache/v/cache": "x",
        ".env": "SECRET=1",
        ".env.local": "SECRET=1",
        "secret.pem": "x",
        "private.key": "x",
        "ignored.txt": "x",
        "notes/keep.txt": "x",
        "extra.log": "x",
    }
    for relative, content in excluded.items():
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (package / "keep.txt").write_text("keep\n", encoding="utf-8")
    (package / ".env.example").write_text("EXAMPLE=1\n", encoding="utf-8")
    (package / ".xadminignore").write_text("# comment\nignored.txt\nnotes/\n*.log\n", encoding="utf-8")
    output = tmp_path / "demo.xadminpkg"

    code, stdout, stderr = _run("package", "build", str(package), "--output", str(output), "--json")
    assert code == 0, stderr
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
    assert "files/keep.txt" in names
    assert "files/.env.example" in names
    for relative in excluded:
        assert f"files/{relative}" not in names, relative
    assert "files/.xadminignore" not in names
    # 清单往返不变：verify 仍通过且 manifest 一致
    code, _stdout, stderr = _run("package", "verify", str(output), "--json")
    assert code == 0, stderr
    with zipfile.ZipFile(output) as archive:
        assert json.loads(archive.read("manifest.json"))["id"] == "acme-demo"


def test_sign_key_id_derivation_override_and_bare_signature_rejected(tmp_path):
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    package = _make_package(tmp_path / "pkg")
    keys = _write_keypair(tmp_path)
    signed = tmp_path / "signed.xadminpkg"

    code, stdout, stderr = _run(
        "package", "build", str(package), "--output", str(signed), "--sign-key", str(keys["private_raw"]), "--json"
    )
    assert code == 0, stderr
    code, stdout, stderr = _run("package", "verify", str(signed), "--key", str(keys["public_raw"]), "--json")
    assert code == 0, stderr
    verified = json.loads(stdout)
    assert verified["signer_key_id"] == "key"
    assert verified["signature_ok"] is True

    overridden = tmp_path / "signed-override.xadminpkg"
    code, _stdout, stderr = _run(
        "package",
        "build",
        str(package),
        "--output",
        str(overridden),
        "--sign-key",
        str(keys["private_pem"]),
        "--key-id",
        "release-2026",
        "--json",
    )
    assert code == 0, stderr
    code, stdout, stderr = _run("package", "verify", str(overridden), "--key", str(keys["public_pem"]), "--json")
    assert code == 0, stderr
    assert json.loads(stdout)["signer_key_id"] == "release-2026"

    with zipfile.ZipFile(signed) as archive:
        checksums = archive.read("checksums.txt")
    private_key = Ed25519PrivateKey.from_private_bytes(keys["private_raw"].read_bytes())
    raw_signature = private_key.sign(checksums)
    legacy = _rewrite_zip(
        signed,
        tmp_path / "legacy.xadminpkg",
        lambda entries: entries.__setitem__("signature.ed25519", base64.b64encode(raw_signature) + b"\n"),
    )
    code, stdout, stderr = _run("package", "verify", str(legacy), "--key", str(keys["public_raw"]), "--json")
    assert code != 0
    payload = json.loads(stdout)
    assert payload["signature_ok"] is False
    assert any("JSON 封装" in problem["message"] for problem in payload["problems"])
