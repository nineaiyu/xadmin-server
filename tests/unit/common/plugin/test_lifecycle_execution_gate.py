# -*- coding: utf-8 -*-
"""执行信任门禁：严格模式下 load / enable / reload / update 都在执行前复核授权."""

from __future__ import annotations

import sys

import pytest

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.package import TrustResolver
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import PluginLoadError, PluginRuntimeManager, PluginState, reset_plugin_manager
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.permissions import PermissionPolicy, reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    events_for,
    lifecycle_source,
    records_for,
    reset_recorded,
    write_plugin,
)

PACKAGE_ID = "acme_exec_gate"


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


@pytest.fixture(autouse=True)
def _clean_globals():
    _drop_runtime_modules()
    reset_recorded()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    yield
    _drop_runtime_modules()
    reset_recorded()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()


def _manager(*, allowed: list[bool], isolation: list[str]) -> PluginRuntimeManager:
    policy = PermissionPolicy(
        trust_resolver=TrustResolver(verified_ids={PACKAGE_ID}),
        enforce_trust=True,
        worker_isolation_resolver=lambda: isolation[0],
        inprocess_opt_in_resolver=lambda package_id: allowed[0] and package_id == PACKAGE_ID,
    )
    return PluginRuntimeManager(permission_policy=policy)


def _inprocess_plugin(parent, value: str = "v1", *, version: str = "1.0.0"):
    return write_plugin(
        parent,
        PACKAGE_ID,
        lifecycle_source(value),
        version=version,
        permissions=("capability.register",),
        sandbox={"mode": "inprocess"},
    )


def test_strict_load_is_rejected_before_module_import(tmp_path):
    root = _inprocess_plugin(tmp_path / "pkg")
    manager = _manager(allowed=[False], isolation=["bwrap"])
    manager.register(root)

    with pytest.raises(PluginLoadError) as exc_info:
        manager.load(PACKAGE_ID)

    assert "inprocess" in str(exc_info.value)
    assert manager.get(PACKAGE_ID).state is PluginState.FAILED
    assert events_for(PACKAGE_ID) == []


def test_strict_enable_is_rejected_after_opt_in_revoked(tmp_path):
    root = _inprocess_plugin(tmp_path / "pkg")
    allowed = [True]
    manager = _manager(allowed=allowed, isolation=["bwrap"])
    manager.register(root)
    assert manager.load(PACKAGE_ID).state is PluginState.LOADED

    allowed[0] = False
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(PACKAGE_ID)

    assert "inprocess" in str(exc_info.value)
    assert manager.get(PACKAGE_ID).state is PluginState.FAILED
    assert "register" not in events_for(PACKAGE_ID)
    assert "on_enable" not in events_for(PACKAGE_ID)


def test_strict_reload_and_update_are_rejected_after_opt_in_revoked(tmp_path):
    root = _inprocess_plugin(tmp_path / "pkg")
    allowed = [True]
    manager = _manager(allowed=allowed, isolation=["bwrap"])
    manager.register(root)
    assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
    assert records_for(PACKAGE_ID, "on_load")[-1]["value"] == "v1"

    allowed[0] = False
    (root / "plugin.py").write_text(lifecycle_source("v2"), encoding="utf-8")
    with pytest.raises(PluginLoadError) as reload_exc:
        manager.reload(PACKAGE_ID)
    assert "inprocess" in str(reload_exc.value)
    assert manager.get(PACKAGE_ID).state is PluginState.ENABLED
    assert records_for(PACKAGE_ID, "on_load")[-1]["value"] == "v1"

    replacement = _inprocess_plugin(tmp_path / "v2", "v3", version="2.0.0")
    with pytest.raises(PluginLoadError) as update_exc:
        manager.update(PACKAGE_ID, replacement)
    assert "inprocess" in str(update_exc.value)
    assert manager.get(PACKAGE_ID).state is PluginState.ENABLED
    assert manager.get(PACKAGE_ID).version == "1.0.0"
    assert records_for(PACKAGE_ID, "on_load")[-1]["value"] == "v1"


def test_strict_subprocess_reload_is_rejected_when_isolation_unavailable(tmp_path):
    root = write_plugin(tmp_path / "pkg", PACKAGE_ID, "VALUE = 1\n", sandbox={"mode": "subprocess"})
    isolation = ["bwrap"]
    manager = _manager(allowed=[False], isolation=isolation)
    manager.register(root)
    assert manager.load(PACKAGE_ID).state is PluginState.LOADED

    isolation[0] = "unknown"
    with pytest.raises(PluginLoadError) as exc_info:
        manager.reload(PACKAGE_ID)

    assert "隔离" in str(exc_info.value)
    assert manager.get(PACKAGE_ID).state is PluginState.LOADED


def test_strict_rollback_is_rejected_after_opt_in_revoked(tmp_path):
    root = _inprocess_plugin(tmp_path / "pkg")
    allowed = [True]
    manager = _manager(allowed=allowed, isolation=["bwrap"])
    manager.register(root)
    assert manager.enable(PACKAGE_ID).state is PluginState.ENABLED
    assert len([item for item in records_for(PACKAGE_ID, "on_load") if item["value"] == "v1"]) == 1

    replacement = write_plugin(
        tmp_path / "v2",
        PACKAGE_ID,
        lifecycle_source("v2", raise_in="on_load"),
        version="2.0.0",
        permissions=("capability.register",),
        sandbox={"mode": "inprocess"},
    )
    original_denial = manager._permission_policy.execution_denial
    seen_versions: list[str] = []

    def _deny_after_new_gate(manifest):
        result = original_denial(manifest)
        seen_versions.append(manifest.version)
        if len(seen_versions) == 1:
            allowed[0] = False
        return result

    manager._permission_policy.execution_denial = _deny_after_new_gate  # type: ignore[method-assign]
    with pytest.raises(PluginLoadError) as exc_info:
        manager.update(PACKAGE_ID, replacement)

    assert "inprocess" in str(exc_info.value)
    assert seen_versions == ["2.0.0", "1.0.0"]
    assert manager.get(PACKAGE_ID).state is PluginState.FAILED
    assert len([item for item in records_for(PACKAGE_ID, "on_load") if item["value"] == "v1"]) == 1
