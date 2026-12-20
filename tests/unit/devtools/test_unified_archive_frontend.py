# -*- coding: utf-8 -*-
"""统一归档（.xadminpkg）前后端一体：构建含前端扩展、联动安装与失败回滚。"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common.core.package import load_package_manifest
from devtools.services.extensions_store import load_runtime_extension_manifests
from devtools.services.extensions_trust import canonical_signature_payload
from devtools.services.plugin_runtime_archive import install_archive_files
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.xadmin_cli.package_archive import build_archive
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)

EXTENSION_ASSETS = {
    "entry.js": b"export default { name: 'acme' };",
    "styles.css": b".acme { color: red; }",
    "locales/zh-CN.json": b'{"title": "Acme"}',
}
EXTENSION_MANIFEST = "xadmin.extension.json"


def _make_extension(
    root: Path,
    *,
    extension_id: str = "acme-demo",
    version: str = "1.0.0",
    signer: tuple[Ed25519PrivateKey, str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in EXTENSION_ASSETS.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    manifest = {
        "schemaVersion": 1,
        "id": extension_id,
        "name": "Acme Demo",
        "version": version,
        "entry": "entry.js",
        "styles": ["styles.css"],
        "locales": {"zh-CN": "locales/zh-CN.json"},
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in EXTENSION_ASSETS.items()},
    }
    if signer is not None:
        private_key, key_id = signer
        signature = private_key.sign(canonical_signature_payload(manifest))
        manifest["signature"] = {
            "algorithm": "ed25519",
            "keyId": key_id,
            "value": base64.b64encode(signature).decode("ascii"),
        }
    (root / EXTENSION_MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return root


def _write_keypair(root: Path, prefix: str = "key") -> tuple[Ed25519PrivateKey, Path, Path]:
    private_key = Ed25519PrivateKey.generate()
    private_path = root / f"{prefix}.priv"
    public_path = root / f"{prefix}.pub"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    return private_key, private_path, public_path


def _build_archive(
    tmp_path: Path,
    *,
    package_id: str = "acme_pkg",
    version: str = "0.1.0",
    source_value: str = "v1",
    frontend_dir: Path | None = None,
    sign_key: Path | None = None,
) -> Path:
    staging = tmp_path / f"staging-{package_id}-{version}-{source_value}"
    plugin_dir = write_plugin(staging, package_id, version=version, source=plugin_source(source_value))
    manifest = load_package_manifest(plugin_dir)
    result, problems = build_archive(manifest, sign_key=sign_key, frontend_dir=frontend_dir)
    assert problems == []
    assert result is not None
    archive = tmp_path / "archives" / f"{package_id}-{version}.xadminpkg"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(result.data)
    return archive


def _tamper_extension_hash(extension_dir: Path) -> None:
    manifest_path = extension_dir / EXTENSION_MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["entry.js"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def test_install_archive_files_installs_backend_and_frontend(tmp_path):
    extension_dir = _make_extension(tmp_path / "built")
    archive = _build_archive(tmp_path, frontend_dir=extension_dir)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"

    result = install_archive_files(archive, runtime_root, extensions_dir=extensions_dir)

    assert result.ok is True, result.problems
    assert result.package_id == "acme_pkg"
    assert result.frontend is True
    assert result.frontend_id == "acme-demo"
    assert result.frontend_version == "1.0.0"
    assert result.extensions_dir == str(extensions_dir)
    assert (runtime_root / "acme_pkg" / "xadmin.json").is_file()
    assert (runtime_root / "acme_pkg" / "plugin.py").is_file()
    installed = extensions_dir / "acme-demo" / "1.0.0"
    assert (installed / EXTENSION_MANIFEST).is_file()
    assert (installed / "entry.js").read_bytes() == EXTENSION_ASSETS["entry.js"]
    assert (installed / "styles.css").read_bytes() == EXTENSION_ASSETS["styles.css"]
    assert (installed / "locales" / "zh-CN.json").read_bytes() == EXTENSION_ASSETS["locales/zh-CN.json"]


def test_install_archive_without_frontend_keeps_legacy_shape(tmp_path):
    archive = _build_archive(tmp_path, frontend_dir=None)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"

    result = install_archive_files(archive, runtime_root, extensions_dir=extensions_dir)

    assert result.ok is True, result.problems
    assert result.frontend is False
    assert result.frontend_id == ""
    assert result.frontend_version == ""
    assert result.extensions_dir == ""
    assert (runtime_root / "acme_pkg" / "xadmin.json").is_file()
    assert not extensions_dir.exists()


def test_host_install_archive_installs_frontend_and_payload(tmp_path):
    extension_dir = _make_extension(tmp_path / "built")
    archive = _build_archive(tmp_path, frontend_dir=extension_dir)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"
    host = RuntimePluginHost(runtime_root)

    payload = host.install_archive(archive, enable=True, extensions_dir=extensions_dir)

    assert payload["ok"] is True, payload
    assert payload["package_id"] == "acme_pkg"
    assert payload["enabled"] is True
    assert payload["frontend"] is True
    assert payload["frontend_id"] == "acme-demo"
    assert payload["frontend_version"] == "1.0.0"
    assert payload["extensions_dir"] == str(extensions_dir)
    assert any(item["id"] == "acme_pkg" for item in payload["plugins"])
    assert (extensions_dir / "acme-demo" / "1.0.0" / "entry.js").is_file()


def test_frontend_verify_failure_leaves_existing_state_untouched(tmp_path):
    old_archive = _build_archive(tmp_path, version="0.1.0", frontend_dir=None)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"
    assert install_archive_files(old_archive, runtime_root).ok is True
    old_manifest = (runtime_root / "acme_pkg" / "xadmin.json").read_bytes()
    existing_extension = extensions_dir / "acme-demo" / "1.0.0"
    existing_extension.mkdir(parents=True)
    (existing_extension / "keep.txt").write_text("old", encoding="utf-8")

    bad_extension = _make_extension(tmp_path / "built-bad")
    _tamper_extension_hash(bad_extension)
    bad_archive = _build_archive(tmp_path, version="0.2.0", frontend_dir=bad_extension)

    result = install_archive_files(bad_archive, runtime_root, overwrite=True, extensions_dir=extensions_dir)

    assert result.ok is False
    assert result.problems and result.problems[0].code == "XADM-PKG-402"
    assert (runtime_root / "acme_pkg" / "xadmin.json").read_bytes() == old_manifest
    assert load_package_manifest(runtime_root / "acme_pkg").version == "0.1.0"
    assert (existing_extension / "keep.txt").read_text(encoding="utf-8") == "old"
    assert sorted(path.name for path in existing_extension.iterdir()) == ["keep.txt"]


def test_frontend_verify_failure_on_fresh_install_creates_no_residue(tmp_path):
    bad_extension = _make_extension(tmp_path / "built-bad")
    _tamper_extension_hash(bad_extension)
    archive = _build_archive(tmp_path, frontend_dir=bad_extension)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"

    result = install_archive_files(archive, runtime_root, extensions_dir=extensions_dir)

    assert result.ok is False
    assert result.problems and result.problems[0].code == "XADM-PKG-402"
    assert not (runtime_root / "acme_pkg").exists()
    assert not extensions_dir.exists()
    assert not (runtime_root / ".history").exists()


def test_frontend_install_failure_rolls_back_backend_to_previous_version(tmp_path):
    old_archive = _build_archive(tmp_path, version="0.1.0", source_value="old", frontend_dir=None)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"
    assert install_archive_files(old_archive, runtime_root).ok is True
    old_manifest_bytes = (runtime_root / "acme_pkg" / "xadmin.json").read_bytes()
    old_plugin_bytes = (runtime_root / "acme_pkg" / "plugin.py").read_bytes()

    extension_dir = _make_extension(tmp_path / "built")
    archive = _build_archive(tmp_path, version="0.2.0", source_value="new", frontend_dir=extension_dir)
    conflict = extensions_dir / "acme-demo" / "1.0.0"
    conflict.parent.mkdir(parents=True)
    conflict.write_text("not-a-directory", encoding="utf-8")

    result = install_archive_files(archive, runtime_root, overwrite=True, extensions_dir=extensions_dir)

    assert result.ok is False
    assert result.problems and result.problems[0].code == "XADM-PKG-409"
    assert (runtime_root / "acme_pkg" / "xadmin.json").read_bytes() == old_manifest_bytes
    assert (runtime_root / "acme_pkg" / "plugin.py").read_bytes() == old_plugin_bytes
    assert conflict.read_text(encoding="utf-8") == "not-a-directory"
    history_dir = runtime_root / ".history"
    history_files = list(history_dir.rglob("*")) if history_dir.exists() else []
    assert not [item for item in history_files if item.is_file()]


def test_frontend_install_failure_on_fresh_install_removes_backend_dir(tmp_path):
    extension_dir = _make_extension(tmp_path / "built")
    archive = _build_archive(tmp_path, frontend_dir=extension_dir)
    runtime_root = tmp_path / "runtime"
    extensions_dir = tmp_path / "extensions"
    conflict = extensions_dir / "acme-demo" / "1.0.0"
    conflict.parent.mkdir(parents=True)
    conflict.write_text("not-a-directory", encoding="utf-8")

    result = install_archive_files(archive, runtime_root, extensions_dir=extensions_dir)

    assert result.ok is False
    assert result.problems and result.problems[0].code == "XADM-PKG-409"
    assert not (runtime_root / "acme_pkg").exists()
    assert conflict.read_text(encoding="utf-8") == "not-a-directory"


def test_signed_frontend_requires_valid_key(tmp_path):
    _archive_key, archive_private, archive_public = _write_keypair(tmp_path, "archive")
    frontend_private, _frontend_private, _frontend_public = _write_keypair(tmp_path, "frontend")

    unsigned_extension = _make_extension(tmp_path / "built-unsigned", version="1.0.0")
    unsigned_archive = _build_archive(
        tmp_path, version="0.1.0", frontend_dir=unsigned_extension, sign_key=archive_private
    )
    runtime_unsigned = tmp_path / "runtime-unsigned"
    extensions_unsigned = tmp_path / "extensions-unsigned"
    unsigned_result = install_archive_files(
        unsigned_archive,
        runtime_unsigned,
        key_path=archive_public,
        extensions_dir=extensions_unsigned,
    )
    assert unsigned_result.ok is True, unsigned_result.problems
    assert (extensions_unsigned / "acme-demo" / "1.0.0" / "entry.js").is_file()

    signed_extension = _make_extension(
        tmp_path / "built-signed",
        version="1.0.0",
        signer=(frontend_private, "frontend-key"),
    )
    signed_archive = _build_archive(tmp_path, version="0.2.0", frontend_dir=signed_extension, sign_key=archive_private)
    runtime_signed = tmp_path / "runtime-signed"
    extensions_signed = tmp_path / "extensions-signed"
    signed_result = install_archive_files(
        signed_archive,
        runtime_signed,
        key_path=archive_public,
        extensions_dir=extensions_signed,
    )
    assert signed_result.ok is False
    assert signed_result.problems and signed_result.problems[0].code == "XADM-PKG-403"
    assert not (runtime_signed / "acme_pkg").exists()
    assert not extensions_signed.exists()


def test_signed_only_rejects_unsigned_inner_manifest_without_residue(tmp_path, settings, monkeypatch):
    base = tmp_path / "base"
    settings.BASE_DIR = str(base)
    archive_key, archive_private, archive_public = _write_keypair(tmp_path, "archive")
    monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "allow-unsigned")
    frontend = _make_extension(tmp_path / "built")
    archive = _build_archive(tmp_path / "buildcase", frontend_dir=frontend, sign_key=archive_private)

    monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "signed-only")
    runtime_root = tmp_path / "runtime"
    extensions_dir = base / "extensions"
    result = install_archive_files(archive, runtime_root, key_path=archive_public, extensions_dir=extensions_dir)

    assert result.ok is False
    assert result.problems[0].code == "XADM-PKG-403"
    message = result.problems[0].message
    assert "xadmin-ext --sign-key" in message
    assert "XADMIN_PACKAGE_SIGNATURE_POLICY=allow-unsigned" in message
    assert not (runtime_root / "acme_pkg").exists()
    assert not (extensions_dir / "acme-demo").exists()


def test_signed_only_accepts_signed_inner_and_indexes_extension(tmp_path, settings, monkeypatch):
    base = tmp_path / "base"
    settings.BASE_DIR = str(base)
    trusted_dir = base / "extensions" / "trusted_keys"
    trusted_dir.mkdir(parents=True)
    archive_key, archive_private, archive_public = _write_keypair(tmp_path, "archive")
    frontend_private, _frontend_private_path, frontend_public = _write_keypair(tmp_path, "frontend")
    (trusted_dir / "frontend-key.pub").write_bytes(frontend_public.read_bytes())
    monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "signed-only")
    frontend = _make_extension(tmp_path / "built", signer=(frontend_private, "frontend-key"))
    archive = _build_archive(tmp_path / "buildcase", frontend_dir=frontend, sign_key=archive_private)
    runtime_root = tmp_path / "runtime"
    extensions_dir = base / "extensions"

    result = install_archive_files(archive, runtime_root, key_path=archive_public, extensions_dir=extensions_dir)

    assert result.ok is True, result.problems
    assert result.frontend is True
    assert result.frontend_trusted is True
    assert result.frontend_trust == "trusted"
    assert result.frontend_signer == "frontend-key"
    assert (extensions_dir / "acme-demo" / "1.0.0" / "entry.js").is_file()
    manifests = load_runtime_extension_manifests(base)
    assert [(item["id"], item["version"]) for item in manifests] == [("acme-demo", "1.0.0")]


def test_package_build_validates_inner_manifest_under_policy(tmp_path, settings, monkeypatch):
    base = tmp_path / "base"
    settings.BASE_DIR = str(base)
    staging = tmp_path / "staging"
    plugin_dir = write_plugin(staging, "acme_pkg", version="0.1.0", source=plugin_source("v1"))
    manifest = load_package_manifest(plugin_dir)
    frontend = _make_extension(tmp_path / "built")

    monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "signed-only")
    result, problems = build_archive(manifest, frontend_dir=frontend)
    assert result is None
    assert problems and problems[0].code == "XADM-PKG-403"
    assert "xadmin-ext --sign-key" in problems[0].message

    monkeypatch.setenv("XADMIN_PACKAGE_SIGNATURE_POLICY", "allow-unsigned")
    result, problems = build_archive(manifest, frontend_dir=frontend)
    assert problems == [] and result is not None
    assert any("signed-only" in warning and "不会进入索引" in warning for warning in result.warnings)
