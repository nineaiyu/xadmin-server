# -*- coding: utf-8 -*-
"""subprocess 模式宿主 API 代理测试：worker 内 ``xadmin_host`` 主动调用宿主受权限校验操作。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from common.core.capability import get_capability, get_capability_record, reset_capabilities
from common.core.events import (
    emit_event,
    register_event_handler,
    reset_event_handlers,
    unregister_event_handler,
)
from common.core.plugin.container import reset_container
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import (
    PluginLoadError,
    PluginRuntimeManager,
    PluginState,
    reset_plugin_manager,
)
from common.core.plugin.lifecycle_subprocess import stop_record_worker
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import write_manifest, write_plugin_source

SEARCH_POINT = "core.search.provider"
CAPABILITY_NAME = "notification.channel.acme"
_MANAGERS: list[PluginRuntimeManager] = []


def _manager() -> PluginRuntimeManager:
    manager = PluginRuntimeManager()
    _MANAGERS.append(manager)
    return manager


def _stop_all_workers() -> None:
    for manager in _MANAGERS:
        for record in manager._records.values():  # noqa: SLF001 测试收尾显式停止持久 worker
            stop_record_worker(record, drop=True)
    _MANAGERS.clear()


@pytest.fixture(autouse=True)
def _clean_globals():
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    yield
    _stop_all_workers()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()


def _write_plugin(
    root: Path,
    package_id: str,
    *,
    permissions: tuple[str, ...],
    source: str,
    version: str = "1.0.0",
    timeout_ms: int | None = None,
) -> Path:
    sandbox: dict[str, object] = {"mode": "subprocess"}
    if timeout_ms is not None:
        sandbox["timeoutMs"] = timeout_ms
    write_manifest(root, package_id, version=version, permissions=permissions, sandbox=sandbox)
    write_plugin_source(root, source, rel="plugin.py")
    return root


def _assert_no_worker_process() -> None:
    psutil = pytest.importorskip("psutil")
    leftovers = [
        child
        for child in psutil.Process(os.getpid()).children(recursive=True)
        if "lifecycle_worker_server" in " ".join(child.cmdline())
    ]
    assert leftovers == []


_EMIT_SOURCE = """
import xadmin_host

CALLS = []


def on_enable(ctx):
    CALLS.append(xadmin_host.emit_event("acme.host_demo", {"v": 1}))


def seen():
    return CALLS
"""

_EMIT_DENIED_CATCH_SOURCE = """
import xadmin_host

ERRORS = []


def on_enable(ctx):
    try:
        xadmin_host.emit_event("acme.host_denied", {"v": 1})
    except Exception as exc:
        ERRORS.append(str(exc))


def errors():
    return ERRORS
"""

_EMIT_DENIED_RAISE_SOURCE = """
import xadmin_host


def on_enable(ctx):
    xadmin_host.emit_event("acme.host_denied", {"v": 1})
"""


def test_host_api_emit_event_delivers_to_host_subscriber(tmp_path):
    package_id = "sub_host_emit"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.publish",),
        source=_EMIT_SOURCE,
    )
    received = []
    register_event_handler("acme.host_demo", received.append)
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED

    assert len(received) == 1
    event = received[0]
    assert event.name == "acme.host_demo"
    assert event.payload == {"v": 1}
    assert event.version == "1"
    assert event.source == package_id
    record = manager._records[package_id]  # noqa: SLF001 测试核验 worker 内模块状态
    assert record.worker is not None
    assert record.worker.invoke("seen") == [1]

    manager.unload(package_id)
    unregister_event_handler("acme.host_demo", received.append)
    _assert_no_worker_process()


def test_host_api_emit_event_requires_permission_and_reports_error_to_plugin(tmp_path):
    package_id = "sub_host_emit_denied"
    caught_root = _write_plugin(
        tmp_path / "caught",
        package_id,
        permissions=(),
        source=_EMIT_DENIED_CATCH_SOURCE,
    )
    received = []
    register_event_handler("acme.host_denied", received.append)
    manager = _manager()
    manager.register(caught_root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert received == []
    record = manager._records[package_id]  # noqa: SLF001 测试核验插件捕获到的错误
    assert record.worker is not None and record.worker.alive
    errors = record.worker.invoke("errors")
    assert len(errors) == 1
    assert "XADM-PKG-410" in errors[0]
    assert "event.publish" in errors[0]
    manager.unload(package_id)
    _assert_no_worker_process()

    raise_id = "sub_host_emit_denied_raise"
    raise_root = _write_plugin(
        tmp_path / "raise",
        raise_id,
        permissions=(),
        source=_EMIT_DENIED_RAISE_SOURCE,
    )
    manager.register(raise_root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(raise_id)
    assert "event.publish" in str(exc_info.value)
    status = manager.get(raise_id)
    assert status is not None and status.state is PluginState.FAILED
    assert received == []
    unregister_event_handler("acme.host_denied", received.append)
    _assert_no_worker_process()


_DYN_EXT_SOURCE = """
import xadmin_host

RESULT = []


def on_enable(ctx):
    RESULT.append(
        xadmin_host.register_extension(
            "core.search.provider",
            "acme.dynamic",
            "search",
            priority=4,
            version="1",
            metadata={"label": "dynamic"},
        )
    )


def result():
    return RESULT


def search(query, limit=2):
    return {"query": query, "limit": limit, "dynamic": True}
"""


def test_host_api_register_extension_dynamic_proxy_revokes_and_survives_reload(tmp_path):
    package_id = "sub_host_ext"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("extension.register",),
        source=_DYN_EXT_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED

    contributions = manager.extension_registry.list_contributions(SEARCH_POINT)
    assert [item.contribution_id for item in contributions] == ["acme.dynamic"]
    contribution = contributions[0]
    assert contribution.package == package_id
    assert contribution.priority == 4
    assert dict(contribution.metadata) == {"label": "dynamic"}
    report = manager.extension_registry.call(SEARCH_POINT, "hello")
    assert report.failures == ()
    assert report.results == ({"query": "hello", "limit": 2, "dynamic": True},)
    record = manager._records[package_id]  # noqa: SLF001 测试核验动态注册返回值
    assert record.worker is not None
    summary = record.worker.invoke("result")[0]
    assert summary == {
        "point_id": SEARCH_POINT,
        "contribution_id": "acme.dynamic",
        "package": package_id,
        "priority": 4,
        "version": "1",
        "metadata": {"label": "dynamic"},
    }

    assert manager.disable(package_id).state is PluginState.DISABLED
    assert manager.extension_registry.list_contributions(SEARCH_POINT) == []

    assert manager.enable(package_id).state is PluginState.ENABLED
    assert [item.contribution_id for item in manager.extension_registry.list_contributions(SEARCH_POINT)] == [
        "acme.dynamic"
    ]
    report = manager.extension_registry.call(SEARCH_POINT, "again")
    assert report.results == ({"query": "again", "limit": 2, "dynamic": True},)

    reloaded = manager.reload(package_id)
    assert reloaded.state is PluginState.ENABLED
    assert reloaded.worker["alive"] is True
    assert [item.contribution_id for item in manager.extension_registry.list_contributions(SEARCH_POINT)] == [
        "acme.dynamic"
    ]
    report = manager.extension_registry.call(SEARCH_POINT, "reload")
    assert report.failures == ()
    assert report.results == ({"query": "reload", "limit": 2, "dynamic": True},)

    manager.unload(package_id)
    assert manager.extension_registry.list_contributions(SEARCH_POINT) == []
    _assert_no_worker_process()


_DYN_CAP_SOURCE = """
import xadmin_host

RESULT = []


def on_enable(ctx):
    RESULT.append(
        xadmin_host.provide_capability(
            "notification.channel.acme",
            "notify",
            version="1",
            metadata={"code": "acme"},
        )
    )


def result():
    return RESULT


def notify(notice, target="default"):
    return {"notice": notice, "target": target}
"""


def test_host_api_provide_capability_dynamic_proxy_and_revokes_on_disable(tmp_path):
    package_id = "sub_host_cap"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("capability.register",),
        source=_DYN_CAP_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED

    record = get_capability_record(CAPABILITY_NAME)
    assert record is not None
    assert record.package == package_id
    assert record.version == "1"
    assert record.metadata == {"code": "acme"}
    provider = get_capability(CAPABILITY_NAME)
    assert callable(provider)
    assert provider({"id": 1}) == {"notice": {"id": 1}, "target": "default"}
    worker = manager._records[package_id].worker  # noqa: SLF001 测试核验动态注册返回值
    assert worker is not None
    assert worker.invoke("result")[0] == {
        "name": CAPABILITY_NAME,
        "package": package_id,
        "version": "1",
        "metadata": {"code": "acme"},
    }

    assert manager.disable(package_id).state is PluginState.DISABLED
    assert get_capability(CAPABILITY_NAME) is None
    assert get_capability_record(CAPABILITY_NAME) is None
    manager.unload(package_id)
    _assert_no_worker_process()


_CONFIG_SOURCE = """
import xadmin_host

RESULT = {}


def on_enable(ctx):
    RESULT["summary"] = xadmin_host.get_config()
    RESULT["version"] = xadmin_host.get_config("version")
    RESULT["owner"] = xadmin_host.get_config("owner")
    RESULT["missing"] = xadmin_host.get_config("missing", "fallback")
    RESULT["mode"] = xadmin_host.get_config("mode")


def result():
    return RESULT
"""

_CONFIG_DENIED_SOURCE = """
import xadmin_host

ERRORS = []


def on_enable(ctx):
    try:
        xadmin_host.get_config()
    except Exception as exc:
        ERRORS.append(str(exc))


def errors():
    return ERRORS
"""


def test_host_api_get_config_summary_key_lookup_and_permission(tmp_path):
    package_id = "sub_host_config"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("settings.read",),
        source=_CONFIG_SOURCE,
        version="2.1.0",
    )
    manager = _manager()
    manager.register(root, metadata={"owner": "ops"})
    assert manager.enable(package_id).state is PluginState.ENABLED

    record = manager._records[package_id]  # noqa: SLF001 测试核验 get_config 返回值
    assert record.worker is not None
    result = record.worker.invoke("result")
    summary = result["summary"]
    assert summary["package_id"] == package_id
    assert summary["version"] == "2.1.0"
    assert summary["path"] == str(root)
    assert summary["metadata"] == {"owner": "ops"}
    assert summary["permissions"] == ["settings.read"]
    assert summary["mode"] == "subprocess"
    assert summary["sandbox"] == {"mode": "subprocess", "timeout_ms": 5000}
    assert result["version"] == "2.1.0"
    assert result["owner"] == "ops"
    assert result["missing"] == "fallback"
    assert result["mode"] == "subprocess"
    manager.unload(package_id)
    _assert_no_worker_process()

    denied_id = "sub_host_config_denied"
    denied_root = _write_plugin(
        tmp_path / "denied",
        denied_id,
        permissions=(),
        source=_CONFIG_DENIED_SOURCE,
    )
    manager.register(denied_root)
    assert manager.enable(denied_id).state is PluginState.ENABLED
    denied_record = manager._records[denied_id]  # noqa: SLF001 测试核验权限错误文案
    assert denied_record.worker is not None and denied_record.worker.alive
    errors = denied_record.worker.invoke("errors")
    assert len(errors) == 1
    assert "XADM-PKG-410" in errors[0]
    assert "settings.read" in errors[0]
    manager.unload(denied_id)
    _assert_no_worker_process()


_ISOLATION_SOURCE = """
import xadmin_host

ERRORS = []
OK = []


def on_enable(ctx):
    calls = [
        ("nope", {}),
        ("emit_event", {"name": ""}),
        ("emit_event", {"name": 123}),
        ("register_extension", {"point_id": "core.search.provider"}),
    ]
    for method, params in calls:
        try:
            xadmin_host.host_call(method, params)
        except Exception as exc:
            ERRORS.append(str(exc))
    OK.append(xadmin_host.emit_event("acme.isolated", {"ok": True}))


def seen():
    return {"errors": ERRORS, "ok": OK}
"""


def test_host_api_invalid_calls_do_not_kill_worker(tmp_path):
    package_id = "sub_host_isolated"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.publish", "extension.register"),
        source=_ISOLATION_SOURCE,
    )
    received = []
    register_event_handler("acme.isolated", received.append)
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    record = manager._records[package_id]  # noqa: SLF001 测试核验非法调用错误与 worker 存活
    assert record.worker is not None and record.worker.alive
    state = record.worker.invoke("seen")
    assert len(state["errors"]) == 4
    assert "未知宿主方法" in state["errors"][0]
    assert "必须是非空字符串" in state["errors"][1]
    assert "必须是非空字符串" in state["errors"][2]
    assert "contribution_id" in state["errors"][3]
    assert state["ok"] == [1]
    assert [event.payload for event in received] == [{"ok": True}]
    assert manager.extension_registry.list_contributions(SEARCH_POINT) == []

    # 后续回调仍可正常执行与发起宿主调用
    assert record.worker.invoke("seen")["ok"] == [1]
    manager.unload(package_id)
    unregister_event_handler("acme.isolated", received.append)
    _assert_no_worker_process()


_SELF_EVENT_SOURCE = """
import xadmin_host

CALLS = []


def on_load(ctx):
    return {"events": [{"event": "acme.self", "handler": "on_self", "priority": 5}]}


def on_enable(ctx):
    count = xadmin_host.emit_event("acme.self", {"n": 1})
    CALLS.append(["enable_emit", count])


def on_self(event):
    CALLS.append(["self", event["payload"]])


def seen():
    return CALLS
"""


def test_host_api_self_subscription_emit_event_does_not_deadlock(tmp_path):
    package_id = "sub_host_self_event"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe", "event.publish"),
        source=_SELF_EVENT_SOURCE,
        timeout_ms=3000,
    )
    received = []
    register_event_handler("acme.self", received.append, priority=0)
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert [event.payload for event in received] == [{"n": 1}]
    record = manager._records[package_id]  # noqa: SLF001 测试核验自身代理被重入保护隔离
    assert record.worker is not None and record.worker.alive
    assert record.worker.invoke("seen") == [["enable_emit", 1]]

    # 回调结束后正常投递事件：自身代理与宿主订阅者都能收到
    assert emit_event("acme.self", {"n": 2}, source="host") == 2
    assert [event.payload for event in received] == [{"n": 1}, {"n": 2}]
    assert record.worker.invoke("seen") == [["enable_emit", 1], ["self", {"n": 2}]]
    manager.unload(package_id)
    unregister_event_handler("acme.self", received.append)
    _assert_no_worker_process()


def test_worker_blocks_direct_host_common_import(tmp_path):
    package_id = "sub_host_import_block"
    source = "import common.core.plugin.permissions\n\n\ndef on_load(ctx):\n    pass\n"
    root = _write_plugin(tmp_path / "pkg", package_id, permissions=(), source=source)
    manager = _manager()
    manager.register(root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.load(package_id)
    assert "禁止直接导入宿主模块" in str(exc_info.value)
    _assert_no_worker_process()


def test_worker_host_call_requires_protocol_main_loop():
    from common.core.plugin import lifecycle_worker_server

    with pytest.raises(RuntimeError) as exc_info:
        lifecycle_worker_server._host_call("emit_event", {"name": "acme.demo"})
    assert "协议主循环" in str(exc_info.value)
    shutdown = lifecycle_worker_server.handle_request({"id": 1, "op": "shutdown"})
    assert shutdown["ok"] is True


_GETTING_SOURCE = """
import xadmin_host

def on_load(ctx):
    pass

def read_greeting():
    return xadmin_host.get_setting("acme.demo.greeting")

def undeclared_key():
    try:
        xadmin_host.get_setting("acme.demo.missing")
        return None
    except Exception as exc:
        return str(exc)

def translate_key():
    return xadmin_host.translate("menu.title", default="fallback", language="zh")
"""

_SETTING_DENIED_SOURCE = """
import xadmin_host

ERRORS = {}

def on_enable(ctx):
    try:
        xadmin_host.get_setting("acme.demo.greeting")
    except Exception as exc:
        ERRORS["permission"] = str(exc)
    try:
        xadmin_host.host_call("no_such_host_method", {})
    except Exception as exc:
        ERRORS["unknown"] = str(exc)

def errors():
    return ERRORS
"""


def _patch_settings_config(monkeypatch, stored: dict[str, str]) -> None:
    import common.core.config as config_module

    class _FakeSysConfig:
        @staticmethod
        def get_data(key: str, default: object = None) -> object:
            if key in stored:
                return {"key": key, "value": stored[key]}
            return default

    monkeypatch.setattr(config_module, "SysConfig", _FakeSysConfig)


def test_host_api_get_setting_reads_saved_env_and_default_and_translate(tmp_path, monkeypatch):
    package_id = "sub_host_setting"
    root = tmp_path / "pkg"
    write_manifest(
        root,
        package_id,
        permissions=("settings.read",),
        sandbox={"mode": "subprocess"},
        extra={"backend": {"settingsSchema": "settings.schema.json"}},
    )
    (root / "settings.schema.json").write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "key": "acme.demo.greeting",
                        "type": "string",
                        "default": "hello-default",
                        "env": "XADMIN_TEST_ACME_GREETING",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    locales = root / "locales"
    locales.mkdir()
    (locales / "zh.json").write_text(json.dumps({"menu": {"title": "菜单"}}), encoding="utf-8")
    write_plugin_source(root, _GETTING_SOURCE, rel="plugin.py")

    stored: dict[str, str] = {}
    _patch_settings_config(monkeypatch, stored)
    monkeypatch.delenv("XADMIN_TEST_ACME_GREETING", raising=False)
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    record = manager._records[package_id]  # noqa: SLF001 测试核验 get_setting 取值
    worker = record.worker
    assert worker is not None

    assert worker.invoke("read_greeting") == "hello-default"
    assert worker.invoke("translate_key") == "菜单"

    monkeypatch.setenv("XADMIN_TEST_ACME_GREETING", "from-env")
    assert worker.invoke("read_greeting") == "from-env"

    stored["acme.demo.greeting"] = "from-db"
    assert worker.invoke("read_greeting") == "from-db"

    error = worker.invoke("undeclared_key")
    assert "acme.demo.missing" in error
    assert "settingsSchema" in error
    manager.unload(package_id)
    _assert_no_worker_process()

    denied_id = "sub_host_setting_denied"
    denied_root = _write_plugin(tmp_path / "denied", denied_id, permissions=(), source=_SETTING_DENIED_SOURCE)
    denied_root.joinpath("xadmin.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "id": denied_id,
                "name": "Denied",
                "version": "1.0.0",
                "kind": "third-party",
                "backend": {"settingsSchema": "settings.schema.json"},
                "sandbox": {"mode": "subprocess"},
            }
        ),
        encoding="utf-8",
    )
    (denied_root / "settings.schema.json").write_text(
        json.dumps({"version": 1, "entries": [{"key": "acme.demo.greeting", "type": "string"}]}),
        encoding="utf-8",
    )
    manager.register(denied_root)
    assert manager.enable(denied_id).state is PluginState.ENABLED
    denied_record = manager._records[denied_id]  # noqa: SLF001 测试权限错误与方法未知错误区分
    assert denied_record.worker is not None
    errors = denied_record.worker.invoke("errors")
    assert "XADM-PKG-410" in errors["permission"]
    assert "settings.read" in errors["permission"]
    assert "未知宿主方法" in errors["unknown"]
    assert "XADM-PKG-410" not in errors["unknown"]
    manager.unload(denied_id)
    _assert_no_worker_process()


_STORAGE_SOURCE = """
import xadmin_host

def on_load(ctx):
    pass

def write_value(value):
    return xadmin_host.storage_set("notes", "k1", value)

def read_value():
    return xadmin_host.storage_get("notes", "k1", "missing")

def delete_value():
    return xadmin_host.storage_delete("notes", "k1")

def list_values():
    return xadmin_host.storage_list("notes")
"""

_STORAGE_DENIED_SOURCE = """
import xadmin_host

ERRORS = []

def on_load(ctx):
    pass

def read():
    try:
        xadmin_host.storage_get("notes", "k1")
    except Exception as exc:
        ERRORS.append(str(exc))

def errors():
    return ERRORS
"""


@pytest.mark.django_db
def test_host_api_storage_roundtrip_survives_worker_and_context_rebuild(tmp_path):
    from common.core.plugin.storage import get_storage_backend, register_storage_backend
    from devtools.services.plugin_runtime_storage import register_django_storage_backend

    original = get_storage_backend()
    assert register_django_storage_backend() is True
    package_id = "sub_host_storage"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("data.read", "data.write"),
        source=_STORAGE_SOURCE,
    )
    manager = _manager()
    try:
        manager.register(root)
        assert manager.enable(package_id).state is PluginState.ENABLED
        worker = manager._records[package_id].worker  # noqa: SLF001 测试核验存储读写
        assert worker is not None
        assert worker.invoke("write_value", [{"count": 2, "nested": [1, True]}])["written"] is True
        assert worker.invoke("read_value") == {"count": 2, "nested": [1, True]}
        assert worker.invoke("list_values") == [{"key": "k1", "data": {"count": 2, "nested": [1, True]}}]

        # 重启 worker 并重建上下文（disable -> enable）后数据仍可读（ORM 后端持久化）
        assert manager.disable(package_id).state is PluginState.DISABLED
        assert manager.enable(package_id).state is PluginState.ENABLED
        record = manager._records[package_id]  # noqa: SLF001
        assert record.worker is not None and record.worker.alive
        assert record.worker.invoke("read_value") == {"count": 2, "nested": [1, True]}
        assert record.worker.invoke("delete_value") == {"deleted": True}
        assert record.worker.invoke("read_value") == "missing"
        manager.unload(package_id)
        _assert_no_worker_process()
    finally:
        register_storage_backend(original)

    denied_id = "sub_host_storage_denied"
    denied_root = _write_plugin(tmp_path / "denied_storage", denied_id, permissions=(), source=_STORAGE_DENIED_SOURCE)
    manager.register(denied_root)
    assert manager.enable(denied_id).state is PluginState.ENABLED
    denied_record = manager._records[denied_id]  # noqa: SLF001 测试存储权限拒绝
    assert denied_record.worker is not None
    denied_record.worker.invoke("read")
    errors = denied_record.worker.invoke("errors")
    assert len(errors) == 1
    assert "XADM-PKG-410" in errors[0]
    assert "data.read" in errors[0]
    manager.unload(denied_id)
    _assert_no_worker_process()
