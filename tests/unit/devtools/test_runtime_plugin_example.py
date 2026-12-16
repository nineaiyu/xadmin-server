# -*- coding: utf-8 -*-
"""示例运行时插件 ``examples/plugins/xadmin-runtime-plugin`` 单测：校验 / 加载 / 热重载 / 卸载."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from common.core.events import list_event_handlers
from common.core.package import host_version, load_package_manifest, validate_package_manifest
from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import write_state
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
)

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_DIR = REPO_ROOT / "examples" / "plugins" / "xadmin-runtime-plugin"
PACKAGE_ID = "xadmin_runtime_plugin"
GREETING = "hello from xadmin_runtime_plugin"


def _assert_no_leak() -> None:
    assert not any(name.startswith("_xadmin_runtime_plugin_") for name in sys.modules)
    assert get_extension_registry().list_contributions("core.search.provider") == []
    assert list_event_handlers("core.plugin.lifecycle") == ()


def _search_values(manager: PluginRuntimeManager, query: str) -> list[dict]:
    report = manager.extension_registry.call("core.search.provider", query)
    assert not report.failures
    values: list[dict] = []
    for result in report.results:
        if isinstance(result, list):
            values.extend(item for item in result if isinstance(item, dict))
    return values


def test_example_manifest_passes_validation_and_declares_security_fields():
    manifest = load_package_manifest(EXAMPLE_DIR)
    problems = validate_package_manifest(
        manifest,
        host_version=host_version(),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    assert problems == []
    assert manifest.id == PACKAGE_ID
    assert manifest.kind == "third-party"
    assert manifest.version == "0.1.0"
    assert manifest.host == ">=5.1,<6"
    assert manifest.sdk_backend == ">=1,<2"
    assert set(manifest.permissions) == {"service.register", "extension.register", "event.subscribe"}
    assert manifest.sandbox.mode == "inprocess"
    assert manifest.sandbox.timeout_ms == 5000
    assert manifest.sandbox.max_concurrency == 4


def test_example_plugin_lifecycle_service_extension_health_and_no_leak():
    manager = PluginRuntimeManager()
    status = manager.register(EXAMPLE_DIR)
    assert status.state is PluginState.DISCOVERED

    loaded = manager.load(PACKAGE_ID)
    assert loaded.state is PluginState.LOADED
    enabled = manager.enable(PACKAGE_ID)
    assert enabled.state is PluginState.ENABLED

    described = manager.describe(PACKAGE_ID)
    assert described["registered"]["services"] == 2
    assert described["registered"]["extensions"] == 1
    assert described["registered"]["events"] == 1
    contributions = get_extension_registry().list_contributions("core.search.provider")
    assert [(item.contribution_id, item.package, item.priority) for item in contributions] == [
        ("xadmin_runtime_plugin.search", PACKAGE_ID, 10)
    ]
    assert _search_values(manager, "hi") == [
        {"title": "Xadmin Runtime Plugin", "value": f"{GREETING}:hi", "source": PACKAGE_ID}
    ]
    assert len(list_event_handlers("core.plugin.lifecycle")) == 1
    health = manager.health()
    assert health["counts"]["total"] == 1
    assert health["counts"]["by_state"]["enabled"] == 1
    assert health["errors"] == {}
    assert health["sandbox"]["policy"]["mode"] == "inprocess"
    assert health["last_transition"]["hook"] == "enable"

    reloaded = manager.reload(PACKAGE_ID)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.restart_count == 1
    assert _search_values(manager, "again")[0]["value"] == f"{GREETING}:again"

    disabled = manager.disable(PACKAGE_ID)
    assert disabled.state is PluginState.DISABLED
    assert get_extension_registry().list_contributions("core.search.provider") == []
    assert list_event_handlers("core.plugin.lifecycle") == ()

    unloaded = manager.unload(PACKAGE_ID)
    assert unloaded.state is PluginState.DISCOVERED
    assert not any(name.startswith("_xadmin_runtime_plugin_") for name in sys.modules)
    _assert_no_leak()


def test_example_plugin_hot_update_demo_value_on_copy(tmp_path):
    plugin_dir = tmp_path / "xadmin-runtime-plugin"
    shutil.copytree(EXAMPLE_DIR, plugin_dir)
    manager = PluginRuntimeManager()
    manager.register(plugin_dir)
    manager.load(PACKAGE_ID)
    manager.enable(PACKAGE_ID)
    assert _search_values(manager, "q")[0]["value"] == f"{GREETING}:q"

    source_path = plugin_dir / "plugin.py"
    text = source_path.read_text(encoding="utf-8")
    source_path.write_text(text.replace(GREETING, "hello from updated runtime plugin"), encoding="utf-8")
    reloaded = manager.reload(PACKAGE_ID)

    assert reloaded.state is PluginState.ENABLED
    assert _search_values(manager, "q")[0]["value"] == "hello from updated runtime plugin:q"
    manager.remove(PACKAGE_ID)
    _assert_no_leak()


def test_example_plugin_host_sync_status_health_and_disable(tmp_path):
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    shutil.copytree(EXAMPLE_DIR, runtime_root / PACKAGE_ID)
    write_state(runtime_root, [PACKAGE_ID])
    host = RuntimePluginHost(runtime_root)

    summary = host.sync()
    assert summary["ok"] is True
    assert PACKAGE_ID in summary["order"]
    plugin = next(item for item in summary["plugins"] if item["id"] == PACKAGE_ID)
    assert plugin["state"] == "enabled"
    assert plugin["enabled"] is True
    assert summary["problems"] == []

    status = host.status(PACKAGE_ID)
    assert status["ok"] is True
    assert status["enabled"] is True
    assert status["service_count"] == 2
    assert status["extensions"][0]["point_id"] == "core.search.provider"
    assert status["manager_status"]["state"] == "enabled"
    health = host.health()
    assert health["ok"] is True
    assert health["counts"]["enabled"] == 1
    assert _search_values(host.manager, "host")[0]["value"] == f"{GREETING}:host"

    disabled = host.disable(PACKAGE_ID)
    assert disabled["ok"] is True
    assert disabled["plugin"]["enabled"] is False
    assert get_extension_registry().list_contributions("core.search.provider") == []
    assert list_event_handlers("core.plugin.lifecycle") == ()
    _assert_no_leak()
