# -*- coding: utf-8 -*-
"""生命周期管理器显式状态契约（LifecycleState + 公开查询/审计行为）回归."""

from __future__ import annotations

import sys

import pytest

from common.core.events import reset_event_handlers
from common.core.plugin.container import ServiceContainer, reset_container
from common.core.plugin.extension_points import ExtensionPointRegistry, reset_extension_points
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.core.plugin.permissions import PermissionPolicy, reset_permission_audit_hooks
from common.core.plugin.sandbox import SandboxManager, reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import write_plugin


@pytest.fixture(autouse=True)
def _clean_globals():
    def _drop_runtime_modules() -> None:
        for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
            sys.modules.pop(name, None)

    def _clean() -> None:
        _drop_runtime_modules()
        reset_container()
        reset_extension_points()
        reset_event_handlers()
        reset_permission_audit_hooks()
        reset_sandbox_manager()

    _clean()
    yield
    _clean()


def _manager() -> PluginRuntimeManager:
    return PluginRuntimeManager(
        container=ServiceContainer(),
        extension_registry=ExtensionPointRegistry(),
        sandbox_manager=SandboxManager(),
        permission_policy=PermissionPolicy(),
    )


def test_manager_state_contract_preserves_public_lifecycle_queries_and_audit(tmp_path):
    plugin_dir = write_plugin(tmp_path, "acme_mgr_contract", source="VALUE = 'v1'\n")
    manager = _manager()
    events: list[dict[str, object]] = []
    hook = manager.register_lifecycle_audit_hook(lambda payload: events.append(dict(payload)))

    registered = manager.register(plugin_dir)

    assert registered.state is PluginState.DISCOVERED
    assert manager.state.records is manager._records
    assert manager.state.plugin_locks is manager._plugin_locks
    assert manager.state.lock is manager._lock
    assert manager.get("acme_mgr_contract").state is PluginState.DISCOVERED
    assert list(manager.resolve_order().order) == ["acme_mgr_contract"]
    assert manager.enable("acme_mgr_contract").state is PluginState.ENABLED

    described = manager.describe("acme_mgr_contract")
    health = manager.health()

    assert described["state"] == "enabled"
    assert health["counts"]["total"] == 1
    assert [item.package_id for item in manager.list_plugins()] == ["acme_mgr_contract"]
    assert set(manager.status_map()) == {"acme_mgr_contract"}
    assert any(item.get("hook") == "enable" for item in events)

    assert manager.unload("acme_mgr_contract").state is PluginState.DISCOVERED
    assert manager.remove("acme_mgr_contract") is True
    assert manager.get("acme_mgr_contract") is None
    assert manager.list_plugins() == []
    assert manager.unregister_lifecycle_audit_hook(hook) is True
    assert manager.unregister_lifecycle_audit_hook(hook) is False
