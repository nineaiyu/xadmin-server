# -*- coding: utf-8 -*-
"""运行时插件宿主显式契约（HostState + RuntimeHostContract）行为回归."""

from __future__ import annotations

from common.core.plugin.lifecycle import PluginState
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_host_contract import RuntimeHostContract
from devtools.services.plugin_runtime_store import read_state
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    clean_runtime_globals,
    events_for,
    plugin_source,
    write_plugin,
)


def test_host_contract_composition_preserves_public_lifecycle_and_watch_behavior(tmp_path):
    write_plugin(tmp_path, "acme_contract", source=plugin_source("v1"))
    host = RuntimePluginHost(tmp_path, state_backend="file")

    assert [item.id for item in host.discover()] == ["acme_contract"]
    enabled = host.enable("acme_contract")

    assert enabled["ok"] is True
    assert enabled["plugin"]["state"] == "enabled"
    assert host.manager.get("acme_contract").state is PluginState.ENABLED
    assert set(host.state.manifests) == {"acme_contract"}
    assert host.state.applied_generation == 0
    assert host.state.watch_stats["syncs"] >= 1
    status = host.status("acme_contract")
    assert status["ok"] is True and status["enabled"] is True
    health = host.health()
    assert health["ok"] is True and health["counts"]["enabled"] == 1

    host.scan_changes()
    (tmp_path / "acme_contract" / "plugin.py").write_text(plugin_source("v2"), encoding="utf-8")
    changed = host.reload_changed()

    assert changed["changed"] is True
    assert changed["changed_ids"] == ["acme_contract"]
    assert changed["reloaded"] == ["acme_contract"]
    assert host.status("acme_contract")["state"] == "enabled"
    assert events_for("acme_contract").count("on_load") == 2

    disabled = host.disable("acme_contract")

    assert disabled["ok"] is True
    assert host.manager.get("acme_contract").state is PluginState.DISCOVERED
    assert read_state(tmp_path)["enabled"] == []


def test_host_contract_has_no_protocol_stub_fallback():
    """所有跨模块契约方法都由真实宿主职责实现，而不是回落到协议空实现。"""

    for name in RuntimeHostContract.__dict__:
        if name.startswith("__") or name == "state":
            continue
        resolved = getattr(RuntimePluginHost, name)
        func = getattr(resolved, "fget", resolved)
        assert not getattr(func, "__qualname__", "").startswith("RuntimeHostContract."), name
