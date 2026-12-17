# -*- coding: utf-8 -*-
"""插件入口源码快照（common.core.plugin.lifecycle_snapshot）单元测试。"""

import sys
import tempfile

import pytest

from common.core.capability import get_capability, reset_capabilities
from common.core.events import reset_event_handlers
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import (
    PluginLoadError,
    PluginRuntimeManager,
    PluginState,
    reset_plugin_manager,
)
from common.core.plugin.lifecycle_loader import MODULE_SOURCE_ATTR, unload_plugin_module
from common.core.plugin.lifecycle_snapshot import (
    ModuleSnapshot,
    capture_module_snapshot,
    load_snapshot_module,
)
from common.core.plugin.lifecycle_snapshot_store import SNAPSHOT_DIR_PREFIX
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    DEFAULT_CAPABILITY,
    DEFAULT_PERMISSIONS,
    write_manifest,
    write_plugin,
    write_plugin_source,
)

SOURCE = "VALUE = 'v1'\nSTATE = []\n"


def _drop_runtime_modules():
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


@pytest.fixture(autouse=True)
def _clean_globals():
    _drop_runtime_modules()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    yield
    _drop_runtime_modules()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()


def test_capture_uses_retained_source_and_rebuild_creates_fresh_module(tmp_path):
    root = write_plugin(tmp_path / "p", "snap_pkg", SOURCE)
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable("snap_pkg")
    record = manager._records["snap_pkg"]  # noqa: SLF001 测试直接校验快照捕获所需内部记录
    old_module = record.module
    old_name = old_module.__name__
    assert getattr(old_module, MODULE_SOURCE_ATTR) == SOURCE
    snapshot = capture_module_snapshot(record)
    assert snapshot is not None
    assert snapshot.source == SOURCE
    assert snapshot.module_file == root / "plugin.py"

    (root / "plugin.py").write_text("VALUE = 'v2'\n", encoding="utf-8")
    old_module.STATE.append("dirty")
    rebuilt = load_snapshot_module(snapshot, 99)
    try:
        assert rebuilt is not old_module
        assert rebuilt.__name__ != old_name
        assert rebuilt.VALUE == "v1"
        assert rebuilt.STATE == []
    finally:
        unload_plugin_module(rebuilt.__name__)


def test_capture_falls_back_when_source_attr_missing(tmp_path):
    root = write_plugin(tmp_path / "p", "snap_fallback", SOURCE)
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable("snap_fallback")
    record = manager._records["snap_fallback"]  # noqa: SLF001 测试直接校验快照回退来源
    assert record.module is not None
    delattr(record.module, MODULE_SOURCE_ATTR)
    snapshot = capture_module_snapshot(record)
    assert snapshot is not None
    assert "VALUE = 'v1'" in snapshot.source


def test_capture_returns_none_for_declarative_plugin(tmp_path):
    root = tmp_path / "decl"
    write_manifest(root, "snap_decl")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.load("snap_decl")
    record = manager._records["snap_decl"]  # noqa: SLF001 测试直接校验无模块插件快照为空
    assert capture_module_snapshot(record) is None


def test_load_snapshot_module_wraps_compile_errors(tmp_path):
    snapshot = ModuleSnapshot(package_id="snap_bad", source="def broken(:\n", module_file=tmp_path / "plugin.py")
    with pytest.raises(PluginLoadError) as exc_info:
        load_snapshot_module(snapshot, 1)
    assert exc_info.value.stage == "import"
    assert [name for name in sys.modules if name.startswith("_xadmin_runtime_plugin_snap_bad")] == []


def _helper_plugin_source(import_line: str, *, raise_in: str = "") -> str:
    body = ""
    if raise_in == "register":
        body = "    raise RuntimeError('new register boom')\n"
    return (
        f"{import_line}\n"
        f"CAPABILITY = {DEFAULT_CAPABILITY!r}\n\n\n"
        "def register(ctx):\n"
        f"{body}"
        "    ctx.provide_capability(CAPABILITY, lambda: VALUE, replace=True)\n"
    )


def test_capture_includes_all_plugin_python_sources(tmp_path):
    root = tmp_path / "full"
    write_manifest(root, "snap_full")
    write_plugin_source(root, "from .helper import VALUE\nVALUE = VALUE\n", rel="plugin.py")
    (root / "helper.py").write_text("VALUE = 'v1'\n", encoding="utf-8")
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "util.py").write_text("X = 1\n", encoding="utf-8")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "junk.py").write_text("JUNK = 1\n", encoding="utf-8")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable("snap_full")
    record = manager._records["snap_full"]  # noqa: SLF001 测试直接校验快照捕获所需内部记录
    snapshot = capture_module_snapshot(record)
    assert snapshot is not None
    assert snapshot.entry == "plugin.py"
    assert snapshot.root == root
    assert {"plugin.py", "helper.py", "pkg/__init__.py", "pkg/util.py"} <= set(snapshot.files)
    assert "__pycache__/junk.py" not in snapshot.files
    assert ".hidden/secret.py" not in snapshot.files


@pytest.mark.parametrize("import_line", ["from .helper import VALUE", "from helper import VALUE"])
@pytest.mark.parametrize("damage", ["corrupt", "delete"])
def test_reload_rollback_uses_snapshot_helpers_when_disk_helper_damaged(tmp_path, import_line, damage):
    package_id = "snap_helper"
    root = tmp_path / "pkg"
    write_manifest(root, package_id, permissions=DEFAULT_PERMISSIONS)
    helper = root / "helper.py"
    helper.write_text("VALUE = 'v1'\n", encoding="utf-8")
    write_plugin_source(root, _helper_plugin_source(import_line), rel="plugin.py")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable(package_id)
    assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    # 新版本不依赖 helper（保证暂存成功），回调失败触发回滚；同时把磁盘 helper 改坏或删除
    write_plugin_source(
        root,
        "CAPABILITY = 'acme.runtime.value'\n\n\ndef register(ctx):\n    raise RuntimeError('new boom')\n",
        rel="plugin.py",
    )
    if damage == "corrupt":
        helper.write_text("def broken(:\n", encoding="utf-8")
    else:
        helper.unlink()
    with pytest.raises(PluginLoadError):
        manager.reload(package_id)
    status = manager.get(package_id)
    assert status.state is PluginState.ENABLED
    assert "new boom" in status.last_error
    assert get_capability(DEFAULT_CAPABILITY)() == "v1"
    assert status.module_name in sys.modules
    runtime_names = [name for name in sys.modules if name.startswith("_xadmin_runtime_plugin_snap_helper_")]
    assert runtime_names
    assert all(name == status.module_name or name.startswith(f"{status.module_name}.") for name in runtime_names)

    # 修好磁盘后再 reload 切到新版本
    helper.write_text("VALUE = 'v2'\n", encoding="utf-8")
    write_plugin_source(root, _helper_plugin_source(import_line), rel="plugin.py")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert get_capability(DEFAULT_CAPABILITY)() == "v2"
    assert reloaded.last_error == ""


def test_helper_update_rolls_back_old_helper_behavior_then_recovers(tmp_path):
    package_id = "snap_helper2"
    root = tmp_path / "pkg"
    write_manifest(root, package_id, permissions=DEFAULT_PERMISSIONS)
    helper = root / "helper.py"
    helper.write_text("VALUE = 'v1'\n", encoding="utf-8")
    write_plugin_source(root, _helper_plugin_source("from .helper import VALUE"), rel="plugin.py")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable(package_id)
    assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    # 磁盘 helper 升到 v2 且新入口回调失败：回滚必须恢复旧 helper 逻辑（v1）
    helper.write_text("VALUE = 'v2'\n", encoding="utf-8")
    write_plugin_source(root, _helper_plugin_source("from .helper import VALUE", raise_in="register"))
    with pytest.raises(PluginLoadError):
        manager.reload(package_id)
    status = manager.get(package_id)
    assert status.state is PluginState.ENABLED
    assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    # 修复入口后切到 v2（使用磁盘新 helper）
    write_plugin_source(root, _helper_plugin_source("from .helper import VALUE"), rel="plugin.py")
    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert get_capability(DEFAULT_CAPABILITY)() == "v2"


def test_snapshot_temp_dirs_are_replaced_and_cleaned(tmp_path, monkeypatch):
    snapshot_root = tmp_path / "snaps"
    snapshot_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshot_root))
    package_id = "snap_clean"
    root = tmp_path / "pkg"
    write_manifest(root, package_id, permissions=DEFAULT_PERMISSIONS)
    (root / "helper.py").write_text("VALUE = 'v1'\n", encoding="utf-8")
    write_plugin_source(root, _helper_plugin_source("from .helper import VALUE"), rel="plugin.py")
    manager = PluginRuntimeManager()
    manager.register(root)
    manager.enable(package_id)
    assert list(snapshot_root.iterdir()) == []

    bad_source = "CAPABILITY = 'acme.runtime.value'\n\n\ndef register(ctx):\n    raise RuntimeError('boom')\n"
    for _ in range(2):
        write_plugin_source(root, bad_source, rel="plugin.py")
        with pytest.raises(PluginLoadError):
            manager.reload(package_id)
        dirs = [item for item in snapshot_root.iterdir() if item.is_dir()]
        assert len(dirs) == 1
        assert dirs[0].name.startswith(SNAPSHOT_DIR_PREFIX)
        assert get_capability(DEFAULT_CAPABILITY)() == "v1"

    write_plugin_source(root, _helper_plugin_source("from .helper import VALUE"), rel="plugin.py")
    assert manager.reload(package_id).state is PluginState.ENABLED
    assert list(snapshot_root.iterdir()) == []
    assert manager.unload(package_id).state is PluginState.DISCOVERED
    assert list(snapshot_root.iterdir()) == []
