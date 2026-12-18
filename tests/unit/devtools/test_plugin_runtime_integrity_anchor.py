# -*- coding: utf-8 -*-
"""归档本地完整性锚定测试：前端 / 多余文件 / 符号链接 / 篡改本地清单 / 缺少制品锚点."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from common.core.package import load_package_manifest
from common.core.plugin.lifecycle import PluginState
from devtools.models import PackageArtifact
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity import INSTALLED_CHECKSUMS_FILENAME
from devtools.services.xadmin_cli.package_archive import build_archive
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)

EXTENSION_ASSETS = {
    "entry.js": b"export default { name: 'acme' };",
    "styles.css": b".acme { color: red; }",
}


def _make_extension(root: Path, *, extension_id: str = "acme-demo", version: str = "1.0.0") -> Path:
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
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in EXTENSION_ASSETS.items()},
    }
    (root / "xadmin.extension.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return root


def _build_archive(
    tmp_path: Path, *, frontend: bool = False, version: str = "0.1.0", value: str = "v1", tag: str | None = None
) -> Path:
    key = tag or version
    staging = tmp_path / f"staging-{key}"
    plugin_dir = write_plugin(staging, "acme_pkg", version=version, source=plugin_source(value))
    manifest = load_package_manifest(plugin_dir)
    frontend_dir = _make_extension(tmp_path / "built", version=version) if frontend else None
    result, problems = build_archive(manifest, frontend_dir=frontend_dir)
    assert problems == []
    assert result is not None
    archive = tmp_path / "archives" / f"acme_pkg-{key}.xadminpkg"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(result.data)
    return archive


def _install_frontend(tmp_path: Path, *, enable: bool = True):
    archive = _build_archive(tmp_path, frontend=True)
    root = tmp_path / "runtime"
    extensions = tmp_path / "extensions"
    host = RuntimePluginHost(root)
    payload = host.install_archive(archive, enable=enable, extensions_dir=extensions)
    assert payload["ok"] is True, payload
    return host, root, extensions / "acme-demo" / "0.1.0"


def _plugin(summary: dict, package_id: str = "acme_pkg") -> dict:
    return next(item for item in summary["plugins"] if item["id"] == package_id)


@pytest.mark.django_db
def test_frontend_tamper_and_extra_file_are_rejected(tmp_path):
    host, _root, extension_dir = _install_frontend(tmp_path)

    (extension_dir / "entry.js").write_bytes(b"export default { name: 'evil' };")
    tampered = host.verify_installation("acme_pkg")
    assert tampered["ok"] is False and tampered["integrity"] == "mismatch"
    assert tampered["problems"][0]["code"] == "XADM-PKG-402"
    assert "前端扩展文件摘要不一致" in tampered["problems"][0]["message"]

    (extension_dir / "extra.js").write_text("injected", encoding="utf-8")
    extra = host.verify_installation("acme_pkg")
    assert extra["ok"] is False
    assert any("多余文件" in item["message"] for item in extra["problems"])

    summary = host.sync()
    assert summary["ok"] is False
    assert _plugin(summary)["enabled"] is False
    assert host.manager.get("acme_pkg").state.value != "enabled"


@pytest.mark.django_db
def test_backend_extra_file_is_rejected(tmp_path):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=True)["ok"] is True

    (root / "acme_pkg" / "injected.py").write_text("VALUE = 'evil'\n", encoding="utf-8")
    result = host.verify_installation("acme_pkg")

    assert result["ok"] is False
    assert any("多余文件" in item["message"] and "injected.py" in item["message"] for item in result["problems"])
    assert _plugin(host.sync())["enabled"] is False


@pytest.mark.django_db
def test_symlink_in_install_tree_is_rejected(tmp_path):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=False)["ok"] is True

    outside = tmp_path / "outside.py"
    outside.write_text(plugin_source("v1"), encoding="utf-8")
    plugin_py = root / "acme_pkg" / "plugin.py"
    plugin_py.unlink()
    plugin_py.symlink_to(outside)

    result = host.verify_installation("acme_pkg")

    assert result["ok"] is False
    assert any("符号链接" in item["message"] for item in result["problems"])
    assert host.enable("acme_pkg")["plugin"]["enabled"] is False
    assert host.manager.get("acme_pkg").state.value != "enabled"


@pytest.mark.django_db
def test_rewriting_local_checksums_cannot_bypass_artifact_anchor(tmp_path):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=True)["ok"] is True

    plugin_py = root / "acme_pkg" / "plugin.py"
    plugin_py.write_text(plugin_source("evil"), encoding="utf-8")
    checksums = root / "acme_pkg" / INSTALLED_CHECKSUMS_FILENAME
    digest = hashlib.sha256(plugin_py.read_bytes()).hexdigest()
    checksums.write_text(f"{digest}  files/plugin.py\n", encoding="utf-8")

    result = host.verify_installation("acme_pkg")

    assert result["ok"] is False and result["integrity"] == "mismatch"
    messages = " ".join(item["message"] for item in result["problems"])
    assert "plugin.py" in messages


@pytest.mark.django_db
def test_missing_artifact_anchor_skips_with_warning_and_strict_blocks_load(tmp_path, caplog):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=False)["ok"] is True
    PackageArtifact.objects.filter(package_id="acme_pkg").delete()

    result = host.verify_installation("acme_pkg")
    assert result["integrity"] == "skipped" and result["ok"] is False
    assert "锚点" in result["problems"][0]["message"]

    outcome = host.enable("acme_pkg")
    assert outcome["ok"] is False
    assert outcome["plugin"]["enabled"] is False
    assert any("锚点" in record.getMessage() for record in caplog.records)


@pytest.mark.django_db
def test_verified_snapshot_is_promoted_on_first_load(tmp_path):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=False)["ok"] is True
    install_dir = root / "acme_pkg"
    before_inode = install_dir.stat().st_ino

    outcome = host.enable("acme_pkg")

    assert outcome["ok"] is True
    assert outcome["plugin"]["enabled"] is True
    assert install_dir.stat().st_ino != before_inode
    assert not (root / ".integrity-work").exists()
    assert host.verify_installation("acme_pkg")["ok"] is True


@pytest.mark.django_db
def test_reload_promotes_verified_snapshot_before_loading(tmp_path):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=True)["ok"] is True
    install_dir = root / "acme_pkg"
    before_inode = install_dir.stat().st_ino

    result = host.reload("acme_pkg")

    assert result["ok"] is True, result
    assert result["plugin"]["enabled"] is True
    assert host.manager.get("acme_pkg").state is PluginState.ENABLED
    assert install_dir.stat().st_ino != before_inode
    assert not (root / ".integrity-work").exists()
    assert host.verify_installation("acme_pkg")["ok"] is True


@pytest.mark.django_db
def test_tampered_reload_is_rejected_before_module_load(tmp_path):
    archive = _build_archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=True)["ok"] is True
    (root / "acme_pkg" / "plugin.py").write_text(plugin_source("evil"), encoding="utf-8")

    result = host.reload("acme_pkg")

    assert result["ok"] is False
    assert any(item["code"] == "XADM-PKG-402" for item in result["problems"])
    assert result["plugin"]["enabled"] is False
    assert host.manager.get("acme_pkg").state is not PluginState.ENABLED
    assert host.verify_installation("acme_pkg")["ok"] is False


@pytest.mark.django_db
def test_same_version_upgrade_reloads_only_after_snapshot_promotion(tmp_path):
    archive_v1 = _build_archive(tmp_path, version="0.1.0", value="v1", tag="v1")
    archive_v2 = _build_archive(tmp_path, version="0.1.0", value="v2", tag="v2")
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive_v1, enable=True)["ok"] is True
    install_dir = root / "acme_pkg"
    before_inode = install_dir.stat().st_ino
    assert "VALUE = 'v1'" in (install_dir / "plugin.py").read_text(encoding="utf-8")

    upgraded = host.upgrade_archive(archive_v2, policy="allow-unsigned")

    assert upgraded["ok"] is True, upgraded
    assert "VALUE = 'v2'" in (install_dir / "plugin.py").read_text(encoding="utf-8")
    assert install_dir.stat().st_ino != before_inode
    status = host.manager.get("acme_pkg")
    assert status is not None and status.version == "0.1.0" and status.state is PluginState.ENABLED
    assert host.verify_installation("acme_pkg")["ok"] is True
