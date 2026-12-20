# -*- coding: utf-8 -*-
"""``xadmin extension ...`` CLI 单测：verify / install / list / remove 与信任策略."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import urllib.error
import zipfile
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command

from devtools.services import extensions_publish
from devtools.services.extensions_store import EXTENSION_MANIFEST_FILENAME
from devtools.services.extensions_trust import canonical_signature_payload

DEFAULT_ASSETS: dict[str, bytes] = {
    "entry.js": b"export default {};",
    "style.css": b".acme { color: red; }",
    "locales/zh-CN.json": b'{"acmeDemo": {}}',
}


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _keypair(tmp_path: Path, key_id: str = "acme-demo"):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    keys_dir = tmp_path / f"keys-{key_id}"
    keys_dir.mkdir(parents=True, exist_ok=True)
    (keys_dir / f"{key_id}.pub").write_bytes(public_bytes)
    return private_key, keys_dir


def _write_built(
    base: Path,
    *,
    extension_id: str = "acme-demo",
    version: str = "1.0.0",
    assets: dict[str, bytes] | None = None,
    sign_key: Any = None,
    key_id: str = "acme-demo",
    manifest_overrides: dict[str, Any] | None = None,
    files_override: dict[str, Any] | None = None,
) -> Path:
    version_dir = base / extension_id / version
    version_dir.mkdir(parents=True, exist_ok=True)
    contents = dict(assets if assets is not None else DEFAULT_ASSETS)
    for relative, content in contents.items():
        target = version_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    files_map = files_override if files_override is not None else {rel: _sha256(data) for rel, data in contents.items()}
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": extension_id,
        "name": "Acme Demo",
        "version": version,
        "entry": "entry.js",
        "styles": ["style.css"],
        "locales": {"zh-CN": "locales/zh-CN.json"},
        "files": files_map,
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    if sign_key is not None:
        signature = sign_key.sign(canonical_signature_payload(manifest))
        manifest["signature"] = {
            "algorithm": "ed25519",
            "keyId": key_id,
            "value": base64.b64encode(signature).decode("ascii"),
        }
    (version_dir / EXTENSION_MANIFEST_FILENAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return version_dir


def _assert_single_json(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    assert text.startswith("{") and text.endswith("}")
    return json.loads(text)


class TestVerify:
    def test_unsigned_allow_unsigned_warns_and_passes(self, tmp_path):
        built = _write_built(tmp_path / "build")
        code, stdout, stderr = _run("extension", "verify", str(built), "--signature-policy", "allow-unsigned", "--json")
        assert code == 0, stderr
        payload = _assert_single_json(stdout)
        assert payload["ok"] is True
        assert payload["action"] == "verify"
        assert payload["id"] == "acme-demo"
        assert payload["version"] == "1.0.0"
        assert payload["signed"] is False
        assert payload["trust"] == "unsigned"
        assert payload["policy"] == "allow-unsigned"
        assert payload["checked_files"] == 3
        assert payload["warnings"]
        assert payload["problems"] == []

    def test_unsigned_signed_only_fails_403(self, tmp_path):
        built = _write_built(tmp_path / "build")
        code, stdout, stderr = _run("extension", "verify", str(built), "--signature-policy", "signed-only", "--json")
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-403"
        assert "XADM-PKG-403" in stderr

    def test_signed_with_trusted_keys_passes(self, tmp_path):
        private_key, keys_dir = _keypair(tmp_path)
        built = _write_built(tmp_path / "build", sign_key=private_key)
        code, stdout, stderr = _run(
            "extension",
            "verify",
            str(built),
            "--trusted-keys",
            str(keys_dir),
            "--signature-policy",
            "signed-only",
            "--json",
        )
        assert code == 0, stderr
        payload = _assert_single_json(stdout)
        assert payload["ok"] is True
        assert payload["signed"] is True
        assert payload["trust"] == "trusted"
        assert payload["warnings"] == []

    def test_signed_with_wrong_key_fails_403(self, tmp_path):
        private_key, _keys_dir = _keypair(tmp_path, key_id="acme-demo")
        _other_key, other_keys_dir = _keypair(tmp_path, key_id="other-key")
        built = _write_built(tmp_path / "build", sign_key=private_key)
        code, stdout, stderr = _run(
            "extension",
            "verify",
            str(built),
            "--trusted-keys",
            str(other_keys_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["trust"] == "untrusted"
        assert payload["problems"][0]["code"] == "XADM-PKG-403"
        assert "XADM-PKG-403" in stderr

    def test_tampered_file_checksum_fails_402(self, tmp_path):
        built = _write_built(tmp_path / "build")
        (built / "entry.js").write_bytes(b"export default { tampered: true };")
        code, stdout, stderr = _run("extension", "verify", str(built), "--signature-policy", "allow-unsigned", "--json")
        assert code == 1
        payload = _assert_single_json(stdout)
        assert any(problem["code"] == "XADM-PKG-402" for problem in payload["problems"])
        assert "XADM-PKG-402" in stderr

    def test_tampered_manifest_signature_fails_403(self, tmp_path):
        private_key, keys_dir = _keypair(tmp_path)
        built = _write_built(tmp_path / "build", sign_key=private_key)
        manifest_path = built / EXTENSION_MANIFEST_FILENAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["name"] = "Tampered"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        code, stdout, _stderr = _run(
            "extension",
            "verify",
            str(built),
            "--trusted-keys",
            str(keys_dir),
            "--signature-policy",
            "signed-only",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["trust"] == "untrusted"
        assert payload["problems"][0]["code"] == "XADM-PKG-403"

    def test_undeclared_extra_file_fails_401(self, tmp_path):
        built = _write_built(tmp_path / "build")
        (built / "extra.txt").write_text("not declared", encoding="utf-8")
        code, stdout, _stderr = _run(
            "extension", "verify", str(built), "--signature-policy", "allow-unsigned", "--json"
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert any(problem["code"] == "XADM-PKG-401" for problem in payload["problems"])
        assert any("extra.txt" in problem["message"] for problem in payload["problems"])

    def test_traversal_in_files_map_fails_401(self, tmp_path):
        built = _write_built(tmp_path / "build", files_override={"../evil.js": "0" * 64})
        code, stdout, _stderr = _run(
            "extension", "verify", str(built), "--signature-policy", "allow-unsigned", "--json"
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert any(problem["code"] == "XADM-PKG-401" for problem in payload["problems"])

    def test_missing_or_bad_manifest_fails_401(self, tmp_path):
        missing = tmp_path / "empty"
        missing.mkdir()
        code, stdout, _stderr = _run("extension", "verify", str(missing), "--json")
        assert code == 1
        assert _assert_single_json(stdout)["problems"][0]["code"] == "XADM-PKG-401"

        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / EXTENSION_MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")
        code, stdout, _stderr = _run("extension", "verify", str(broken), "--json")
        assert code == 1
        assert _assert_single_json(stdout)["problems"][0]["code"] == "XADM-PKG-401"

    def test_symlink_in_build_dir_fails_401(self, tmp_path):
        built = _write_built(tmp_path / "build")
        outside = tmp_path / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        try:
            (built / "linked.txt").symlink_to(outside)
        except OSError:
            pytest.skip("当前文件系统不支持符号链接")
        code, stdout, _stderr = _run(
            "extension", "verify", str(built), "--signature-policy", "allow-unsigned", "--json"
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert any(problem["code"] == "XADM-PKG-401" for problem in payload["problems"])


class TestInstallListRemove:
    def test_install_list_and_remove(self, tmp_path):
        extensions_dir = tmp_path / "extensions"
        built_v1 = _write_built(tmp_path / "build-v1", version="1.0.0")
        code, stdout, stderr = _run(
            "extension",
            "install",
            str(built_v1),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        installed = _assert_single_json(stdout)
        assert installed["ok"] is True
        assert installed["action"] == "install"
        assert installed["path"] == str(extensions_dir / "acme-demo" / "1.0.0")
        assert (extensions_dir / "acme-demo" / "1.0.0" / "entry.js").is_file()
        assert (extensions_dir / "acme-demo" / "1.0.0" / EXTENSION_MANIFEST_FILENAME).is_file()

        code, stdout, _stderr = _run("extension", "list", "--dir", str(extensions_dir), "--json")
        assert code == 0
        listed = _assert_single_json(stdout)
        assert listed["ok"] is True
        assert listed["count"] == 1
        entry = listed["extensions"][0]
        assert entry["id"] == "acme-demo"
        assert entry["version"] == "1.0.0"
        assert entry["path"] == str(extensions_dir / "acme-demo" / "1.0.0")
        assert entry["trust"] == "unsigned"
        assert entry["signed"] is False

        built_v2 = _write_built(tmp_path / "build-v2", version="2.0.0")
        code, _stdout, stderr = _run(
            "extension",
            "install",
            str(built_v2),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        code, stdout, _stderr = _run("extension", "list", "--dir", str(extensions_dir), "--json")
        assert _assert_single_json(stdout)["count"] == 2

        code, stdout, _stderr = _run(
            "extension", "remove", "acme-demo", "--version", "1.0.0", "--dir", str(extensions_dir), "--json"
        )
        assert code == 0
        removed = _assert_single_json(stdout)
        assert removed["ok"] is True
        assert removed["version"] == "1.0.0"
        assert not (extensions_dir / "acme-demo" / "1.0.0").exists()
        assert (extensions_dir / "acme-demo" / "2.0.0").is_dir()
        code, stdout, _stderr = _run("extension", "list", "--dir", str(extensions_dir), "--json")
        remaining = _assert_single_json(stdout)
        assert remaining["count"] == 1
        assert remaining["extensions"][0]["version"] == "2.0.0"

        code, stdout, _stderr = _run("extension", "remove", "acme-demo", "--dir", str(extensions_dir), "--json")
        assert code == 0
        assert _assert_single_json(stdout)["ok"] is True
        assert not (extensions_dir / "acme-demo").exists()

    def test_install_same_version_requires_force(self, tmp_path):
        extensions_dir = tmp_path / "extensions"
        first = _write_built(tmp_path / "build-first", assets={**DEFAULT_ASSETS, "entry.js": b"export default 1;"})
        code, _stdout, stderr = _run(
            "extension",
            "install",
            str(first),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr

        second = _write_built(tmp_path / "build-second", assets={**DEFAULT_ASSETS, "entry.js": b"export default 2;"})
        code, stdout, stderr = _run(
            "extension",
            "install",
            str(second),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        conflict = _assert_single_json(stdout)
        assert conflict["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-409" in stderr
        assert (extensions_dir / "acme-demo" / "1.0.0" / "entry.js").read_bytes() == b"export default 1;"

        code, stdout, stderr = _run(
            "extension",
            "install",
            str(second),
            "--dir",
            str(extensions_dir),
            "--force",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        assert _assert_single_json(stdout)["ok"] is True
        assert (extensions_dir / "acme-demo" / "1.0.0" / "entry.js").read_bytes() == b"export default 2;"

    def test_install_failed_verify_does_not_write(self, tmp_path):
        extensions_dir = tmp_path / "extensions"
        built = _write_built(tmp_path / "build")
        code, stdout, _stderr = _run(
            "extension",
            "install",
            str(built),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "signed-only",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-403"
        assert not (extensions_dir / "acme-demo").exists()

    def test_signed_install_and_list_trust_status(self, tmp_path, monkeypatch):
        private_key, keys_dir = _keypair(tmp_path)
        extensions_dir = tmp_path / "extensions"
        built = _write_built(tmp_path / "build", sign_key=private_key)
        code, stdout, stderr = _run(
            "extension",
            "install",
            str(built),
            "--dir",
            str(extensions_dir),
            "--trusted-keys",
            str(keys_dir),
            "--signature-policy",
            "signed-only",
            "--json",
        )
        assert code == 0, stderr
        assert _assert_single_json(stdout)["trust"] == "trusted"

        unsigned_built = _write_built(tmp_path / "build-unsigned", extension_id="beta-ext", version="1.0.0")
        code, _stdout, stderr = _run(
            "extension",
            "install",
            str(unsigned_built),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr

        monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "signed-only")
        code, stdout, _stderr = _run(
            "extension",
            "list",
            "--dir",
            str(extensions_dir),
            "--trusted-keys",
            str(keys_dir),
            "--json",
        )
        entries = {item["id"]: item for item in _assert_single_json(stdout)["extensions"]}
        assert entries["acme-demo"]["trust"] == "trusted"
        assert entries["acme-demo"]["trusted"] is True
        assert entries["acme-demo"]["signed"] is True
        assert entries["beta-ext"]["trust"] == "unsigned"
        assert entries["beta-ext"]["trusted"] is False

    def test_install_rejects_symlink_target_parent(self, tmp_path):
        extensions_dir = tmp_path / "extensions"
        outside = tmp_path / "outside"
        extensions_dir.mkdir()
        outside.mkdir()
        try:
            (extensions_dir / "acme-demo").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("当前文件系统不支持符号链接")
        built = _write_built(tmp_path / "build")
        code, stdout, _stderr = _run(
            "extension",
            "install",
            str(built),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        assert _assert_single_json(stdout)["problems"][0]["code"] == "XADM-PKG-409"
        assert list(outside.iterdir()) == []

    def test_remove_missing_and_invalid_id(self, tmp_path):
        extensions_dir = tmp_path / "extensions"
        code, stdout, stderr = _run("extension", "remove", "ghost", "--dir", str(extensions_dir), "--json")
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-301"
        assert "XADM-PKG-301" in stderr

        code, stdout, _stderr = _run("extension", "remove", "../evil", "--dir", str(extensions_dir), "--json")
        assert code == 1
        assert _assert_single_json(stdout)["problems"][0]["code"] == "XADM-PKG-401"

    def test_human_outputs_and_empty_list(self, tmp_path):
        extensions_dir = tmp_path / "extensions"
        code, stdout, _stderr = _run("extension", "list", "--dir", str(extensions_dir))
        assert code == 0
        assert "[xadmin extension list]" in stdout
        assert "未发现已安装的 runtime 扩展" in stdout

        built = _write_built(tmp_path / "build")
        code, stdout, _stderr = _run("extension", "verify", str(built), "--signature-policy", "allow-unsigned")
        assert code == 0
        assert "[xadmin extension verify] acme-demo@1.0.0 通过" in stdout
        assert "告警" in stdout

        code, stdout, _stderr = _run(
            "extension",
            "install",
            str(built),
            "--dir",
            str(extensions_dir),
            "--signature-policy",
            "allow-unsigned",
        )
        assert code == 0
        assert "[xadmin extension install] acme-demo@1.0.0" in stdout

        code, stdout, _stderr = _run("extension", "list", "--dir", str(extensions_dir))
        assert code == 0
        assert "acme-demo" in stdout
        assert "信任" in stdout

        code, stdout, _stderr = _run("extension", "remove", "acme-demo", "--dir", str(extensions_dir))
        assert code == 0
        assert "[xadmin extension remove] acme-demo" in stdout


class TestPack:
    def test_pack_creates_versioned_zip(self, tmp_path):
        built = _write_built(tmp_path / "build")
        output = tmp_path / "out" / "acme-demo-1.0.0.zip"
        code, stdout, stderr = _run(
            "extension",
            "pack",
            str(built),
            "--output",
            str(output),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        payload = _assert_single_json(stdout)
        assert payload["ok"] is True
        assert payload["action"] == "pack"
        assert payload["id"] == "acme-demo"
        assert payload["version"] == "1.0.0"
        assert payload["output"] == str(output)
        assert payload["files"] == len(DEFAULT_ASSETS) + 1
        assert payload["problems"] == []

        with zipfile.ZipFile(output) as archive:
            names = sorted(archive.namelist())
            assert names == sorted(
                [
                    f"acme-demo/1.0.0/{EXTENSION_MANIFEST_FILENAME}",
                    *(f"acme-demo/1.0.0/{relative}" for relative in DEFAULT_ASSETS),
                ]
            )
            assert archive.read("acme-demo/1.0.0/entry.js") == DEFAULT_ASSETS["entry.js"]
            manifest = json.loads(archive.read(f"acme-demo/1.0.0/{EXTENSION_MANIFEST_FILENAME}"))
            assert manifest["id"] == "acme-demo"
            assert manifest["version"] == "1.0.0"

    def test_pack_failure_does_not_write_output(self, tmp_path):
        built = _write_built(tmp_path / "build")
        output = tmp_path / "out" / "acme-demo-1.0.0.zip"
        code, stdout, stderr = _run(
            "extension",
            "pack",
            str(built),
            "--output",
            str(output),
            "--signature-policy",
            "signed-only",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-403"
        assert "XADM-PKG-403" in stderr
        assert not output.exists()

    def test_pack_rejects_undeclared_extra_file(self, tmp_path):
        built = _write_built(tmp_path / "build")
        (built / "extra.txt").write_text("not declared", encoding="utf-8")
        output = tmp_path / "out" / "acme-demo-1.0.0.zip"
        code, stdout, _stderr = _run(
            "extension",
            "pack",
            str(built),
            "--output",
            str(output),
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert any(problem["code"] == "XADM-PKG-401" for problem in payload["problems"])
        assert not output.exists()


class TestPublish:
    def _stub_sender(self, monkeypatch, result, captured: dict[str, Any]):
        def _fake_send(*, url, token, archive_path, force=False):
            captured.update({"url": url, "token": token, "force": force})
            with zipfile.ZipFile(archive_path) as archive:
                captured["names"] = sorted(archive.namelist())
                captured["entry"] = archive.read("acme-demo/1.0.0/entry.js")
            if isinstance(result, BaseException):
                raise result
            return result

        monkeypatch.setattr(extensions_publish, "send_extension_archive", _fake_send)

    def test_publish_success_payload_and_upload_contents(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        captured: dict[str, Any] = {}
        server_payload = {
            "ok": True,
            "action": "install",
            "id": "acme-demo",
            "version": "1.0.0",
            "path": "/srv/extensions/acme-demo/1.0.0",
            "trust": "unsigned",
            "signed": False,
            "policy": "allow-unsigned",
            "warnings": [],
            "problems": [],
        }
        self._stub_sender(monkeypatch, (200, server_payload), captured)
        code, stdout, stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--token",
            "secret-token",
            "--force",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        payload = _assert_single_json(stdout)
        assert payload["ok"] is True
        assert payload["action"] == "publish"
        assert payload["id"] == "acme-demo"
        assert payload["version"] == "1.0.0"
        assert payload["url"] == "https://xadmin.example.test"
        assert payload["status"] == 200
        assert payload["path"] == "/srv/extensions/acme-demo/1.0.0"
        assert payload["problems"] == []
        assert payload["response"]["ok"] is True

        assert captured["url"] == "https://xadmin.example.test"
        assert captured["token"] == "secret-token"
        assert captured["force"] is True
        assert f"acme-demo/1.0.0/{EXTENSION_MANIFEST_FILENAME}" in captured["names"]
        assert "acme-demo/1.0.0/entry.js" in captured["names"]
        assert captured["entry"] == DEFAULT_ASSETS["entry.js"]

    def test_publish_server_conflict_returns_structured_problem(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        captured: dict[str, Any] = {}
        conflict = {
            "ok": False,
            "detail": "扩展版本已存在",
            "problems": [{"code": "XADM-PKG-409", "message": "扩展版本已存在"}],
        }
        self._stub_sender(monkeypatch, (409, conflict), captured)
        code, stdout, stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test/",
            "--token",
            "secret-token",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["status"] == 409
        assert payload["problems"][0]["code"] == "XADM-PKG-409"
        assert payload["response"]["ok"] is False
        assert "XADM-PKG-409" in stderr
        assert captured["force"] is False

    def test_publish_unwraps_api_envelope(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        captured: dict[str, Any] = {}
        envelope = {
            "code": 1000,
            "detail": "Operation successful",
            "data": {
                "ok": True,
                "action": "install",
                "id": "acme-demo",
                "version": "1.0.0",
                "path": "/srv/extensions/acme-demo/1.0.0",
                "trust": "unsigned",
                "signed": False,
                "policy": "allow-unsigned",
                "warnings": [],
                "problems": [],
            },
        }
        self._stub_sender(monkeypatch, (200, envelope), captured)
        code, stdout, stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--token",
            "secret-token",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        payload = _assert_single_json(stdout)
        assert payload["ok"] is True
        assert payload["id"] == "acme-demo"
        assert payload["path"] == "/srv/extensions/acme-demo/1.0.0"
        assert payload["response"]["code"] == 1000

    def test_publish_network_error_becomes_structured_problem(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        captured: dict[str, Any] = {}
        self._stub_sender(monkeypatch, urllib.error.URLError("connection refused"), captured)
        code, stdout, stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--token",
            "secret-token",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-437"
        assert "发布请求失败" in payload["problems"][0]["message"]
        assert "XADM-PKG-437" in stderr

    def test_publish_service_network_failure_uses_437(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")

        def _raise(**_kwargs):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(extensions_publish, "send_extension_archive", _raise)
        assert extensions_publish.NETWORK_PROBLEM_CODE == "XADM-PKG-437"
        result = extensions_publish.publish_extension(
            built,
            url="https://xadmin.example.test",
            token="secret-token",
            policy="allow-unsigned",
        )
        assert result.ok is False
        assert result.problems[0].code == "XADM-PKG-437"

    def test_publish_token_env_fallback_and_flag_priority(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        captured: dict[str, Any] = {}
        payload_ok = {"ok": True, "action": "install", "id": "acme-demo", "version": "1.0.0"}
        monkeypatch.setenv("XADMIN_EXT_PUBLISH_TOKEN", "env-token")
        self._stub_sender(monkeypatch, (200, payload_ok), captured)

        code, stdout, stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        assert captured["token"] == "env-token"
        assert _assert_single_json(stdout)["ok"] is True

        code, _stdout, stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--token",
            "flag-token",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 0, stderr
        assert captured["token"] == "flag-token"

    def test_publish_missing_token_env_and_flag_returns_001(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        monkeypatch.delenv("XADMIN_EXT_PUBLISH_TOKEN", raising=False)

        code, stdout, _stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--signature-policy",
            "allow-unsigned",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["problems"][0]["code"] == "XADM-PKG-001"
        assert "token" in payload["problems"][0]["message"]

    def test_publish_local_verify_failure_skips_upload(self, tmp_path, monkeypatch):
        built = _write_built(tmp_path / "build")
        called = {"sent": False}

        def _fake_send(**_kwargs):
            called["sent"] = True
            return 200, {"ok": True}

        monkeypatch.setattr(extensions_publish, "send_extension_archive", _fake_send)
        code, stdout, _stderr = _run(
            "extension",
            "publish",
            str(built),
            "--url",
            "https://xadmin.example.test",
            "--token",
            "secret-token",
            "--signature-policy",
            "signed-only",
            "--json",
        )
        assert code == 1
        payload = _assert_single_json(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-403"
        assert called["sent"] is False

    def test_send_extension_archive_builds_multipart_request(self, tmp_path, monkeypatch):
        archive = tmp_path / "acme-demo-1.0.0.zip"
        archive.write_bytes(b"PK\x03\x04fake-zip-bytes")
        captured: dict[str, Any] = {}

        class _FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"ok": true, "id": "acme-demo"}'

        def _fake_urlopen(request, timeout=None):
            captured["request"] = request
            captured["timeout"] = timeout
            return _FakeResponse()

        monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

        status, payload = extensions_publish.send_extension_archive(
            url="https://xadmin.example.test/",
            token="secret-token",
            archive_path=archive,
            force=True,
        )

        assert status == 200
        assert payload == {"ok": True, "id": "acme-demo"}
        request = captured["request"]
        assert request.full_url == "https://xadmin.example.test/api/xadmin/extensions-admin/install"
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Bearer secret-token"
        content_type = request.get_header("Content-type")
        assert content_type.startswith("multipart/form-data; boundary=")
        assert request.get_header("Accept") == "application/json"
        body = request.data
        assert b'name="force"' in body
        assert b"true" in body
        assert b'name="file"; filename="acme-demo-1.0.0.zip"' in body
        assert b"fake-zip-bytes" in body
        assert captured["timeout"] == extensions_publish.DEFAULT_TIMEOUT_SECONDS

    def test_send_extension_archive_returns_http_error_payload(self, tmp_path, monkeypatch):
        archive = tmp_path / "acme-demo-1.0.0.zip"
        archive.write_bytes(b"PK\x03\x04fake-zip-bytes")

        def _fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                409,
                "Conflict",
                hdrs=None,
                fp=io.BytesIO(b'{"ok": false, "problems": [{"code": "XADM-PKG-409"}]}'),
            )

        monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

        status, payload = extensions_publish.send_extension_archive(
            url="https://xadmin.example.test",
            token="secret-token",
            archive_path=archive,
        )

        assert status == 409
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-409"


@pytest.mark.django_db
def test_cli_install_and_remove_audit_actor(tmp_path, settings):
    path = Path(tmp_path)
    extension_base = path / "base"
    settings.BASE_DIR = str(extension_base)
    extensions_dir = extension_base / "extensions"
    built = _write_built(path / "build")
    code, stdout, stderr = _run(
        "extension",
        "install",
        str(built),
        "--dir",
        str(extensions_dir),
        "--signature-policy",
        "allow-unsigned",
        "--actor",
        "cli-bot",
        "--json",
    )
    assert code == 0, stderr
    assert _assert_single_json(stdout)["ok"] is True
    from audit.models import OperationLog
    from devtools.models import PackageLifecycleEvent

    log = OperationLog.objects.filter(module="plugin:lifecycle", object_pk="acme-demo").latest("created_time")
    assert '"actor": "cli-bot"' in str(log.changes)
    assert "extension-install" in str(log.changes)
    assert (
        PackageLifecycleEvent.objects.filter(package_id="acme-demo", action="extension-install").first().actor
        == "cli-bot"
    )

    code, stdout, stderr = _run(
        "extension",
        "remove",
        "acme-demo",
        "--dir",
        str(extensions_dir),
        "--actor",
        "cli-bot",
        "--json",
    )
    assert code == 0, stderr
    assert _assert_single_json(stdout)["ok"] is True
    log = OperationLog.objects.filter(module="plugin:lifecycle", object_pk="acme-demo").latest("created_time")
    assert "extension-remove" in str(log.changes)


@pytest.mark.django_db
def test_cli_managed_extension_remove_rejected(tmp_path, settings):
    path = Path(tmp_path)
    extension_base = path / "base"
    settings.BASE_DIR = str(extension_base)
    extensions_dir = extension_base / "extensions"
    built = _write_built(path / "build")
    code, _stdout, stderr = _run(
        "extension",
        "install",
        str(built),
        "--dir",
        str(extensions_dir),
        "--signature-policy",
        "allow-unsigned",
        "--json",
    )
    assert code == 0, stderr
    from devtools.models import PackageInstallation

    PackageInstallation.objects.create(
        package_id="acme_pkg",
        version="0.1.0",
        source="runtime_archive",
        mode="runtime",
        path=str(path / "runtime" / "acme_pkg"),
        frontend_id="acme-demo",
        frontend_version="1.0.0",
        extensions_dir=str(extensions_dir),
    )
    code, stdout, _stderr = _run(
        "extension",
        "remove",
        "acme-demo",
        "--dir",
        str(extensions_dir),
        "--json",
    )
    assert code == 1
    payload = _assert_single_json(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-428"
    assert "统一包 acme_pkg" in payload["problems"][0]["message"]
    assert (extensions_dir / "acme-demo" / "1.0.0").is_dir()


def test_list_uses_unified_trusted_keys_dir_with_custom_extensions_dir(tmp_path, settings):
    base = tmp_path / "base"
    settings.BASE_DIR = str(base)
    private_key, keys_dir = _keypair(tmp_path)
    built = _write_built(tmp_path / "build", sign_key=private_key)
    custom_dir = tmp_path / "custom" / "extensions"
    code, _stdout, stderr = _run(
        "extension",
        "install",
        str(built),
        "--dir",
        str(custom_dir),
        "--trusted-keys",
        str(keys_dir),
        "--signature-policy",
        "signed-only",
        "--json",
    )
    assert code == 0, stderr
    default_keys = base / "extensions" / "trusted_keys"
    default_keys.mkdir(parents=True)
    for key_file in keys_dir.iterdir():
        (default_keys / key_file.name).write_bytes(key_file.read_bytes())
    from devtools.services.extensions_install import list_installed_extensions

    entries = list_installed_extensions(custom_dir, policy="signed-only")
    assert entries and entries[0]["trusted"] is True
    assert entries[0]["trust"] == "trusted"
