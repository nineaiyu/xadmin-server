# -*- coding: utf-8 -*-
"""插件入口源码快照（common.core.plugin.lifecycle_snapshot）单元测试。"""

import sys

import pytest

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import PluginLoadError, PluginRuntimeManager, reset_plugin_manager
from common.core.plugin.lifecycle_loader import MODULE_SOURCE_ATTR, unload_plugin_module
from common.core.plugin.lifecycle_snapshot import (
    ModuleSnapshot,
    capture_module_snapshot,
    load_snapshot_module,
)
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import write_manifest, write_plugin

SOURCE = "VALUE = 'v1'\nSTATE = []\n"


def _drop_runtime_modules():
    for name in list(sys.modules):
        if name.startswith("_xadmin_runtime_plugin_"):
            sys.modules.pop(name, None)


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
