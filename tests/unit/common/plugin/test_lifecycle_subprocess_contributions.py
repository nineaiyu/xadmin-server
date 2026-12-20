# -*- coding: utf-8 -*-
"""subprocess 模式声明式注册测试：回调返回声明经宿主代理注册扩展点 / 能力 / 事件并走 worker RPC。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from common.core.capability import get_capability, get_capability_record, reset_capabilities
from common.core.events import (
    emit_event,
    list_event_handlers,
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
from common.core.plugin.lifecycle_subprocess import (
    apply_declaration_payload,
    parse_contribution_declarations,
    stop_record_worker,
)
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import write_manifest, write_plugin_source

SEARCH_POINT = "core.search.provider"
CAPABILITY_NAME = "notification.channel.acme"
DEMO_EVENT = "acme.demo"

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
    timeout_ms: int | None = None,
) -> Path:
    sandbox: dict[str, object] = {"mode": "subprocess"}
    if timeout_ms is not None:
        sandbox["timeoutMs"] = timeout_ms
    write_manifest(root, package_id, permissions=permissions, sandbox=sandbox)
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


_SEARCH_SOURCE = """
def on_enable(ctx):
    return {
        "extensions": [
            {
                "point_id": "core.search.provider",
                "contribution_id": "acme.search",
                "handler": "search",
                "priority": 5,
                "version": "1",
                "metadata": {"label": "acme"},
            }
        ]
    }


def search(query, limit=3):
    return {"query": query, "limit": limit, "length": len(query)}
"""

_CAPABILITY_SOURCE = """
def on_enable(ctx):
    return {
        "capabilities": [
            {
                "name": "notification.channel.acme",
                "provider": "notify",
                "version": "1",
                "metadata": {"code": "acme"},
            }
        ]
    }


def notify(notice, target="default"):
    return {"notice": notice, "target": target}
"""


def test_subprocess_extension_declaration_registers_proxy_and_revokes_on_disable(tmp_path):
    package_id = "sub_contrib_ext"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("extension.register",),
        source=_SEARCH_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    enabled = manager.enable(package_id)
    assert enabled.state is PluginState.ENABLED

    contributions = manager.extension_registry.list_contributions(SEARCH_POINT)
    assert [item.contribution_id for item in contributions] == ["acme.search"]
    contribution = contributions[0]
    assert contribution.package == package_id
    assert contribution.priority == 5
    assert dict(contribution.metadata) == {"label": "acme"}

    report = manager.extension_registry.call(SEARCH_POINT, "hello")
    assert report.failures == ()
    assert report.results == ({"query": "hello", "limit": 3, "length": 5},)

    report = manager.extension_registry.call(SEARCH_POINT, query="hi", limit=1)
    assert report.failures == ()
    assert report.results == ({"query": "hi", "limit": 1, "length": 2},)

    assert manager.disable(package_id).state is PluginState.DISABLED
    assert manager.extension_registry.list_contributions(SEARCH_POINT) == []

    # 禁用后重新启用应重新注册代理，新 worker 可继续调用
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert [item.contribution_id for item in manager.extension_registry.list_contributions(SEARCH_POINT)] == [
        "acme.search"
    ]
    report = manager.extension_registry.call(SEARCH_POINT, "again")
    assert report.failures == ()
    assert report.results == ({"query": "again", "limit": 3, "length": 5},)
    manager.unload(package_id)
    _assert_no_worker_process()


def test_subprocess_capability_declaration_registers_proxy_and_revokes_on_disable(tmp_path):
    package_id = "sub_contrib_cap"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("capability.register",),
        source=_CAPABILITY_SOURCE,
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
    payload = {"id": 1, "tags": ["a", None, True]}
    assert provider(payload) == {"notice": payload, "target": "default"}
    assert provider(notice="ping", target="ops") == {"notice": "ping", "target": "ops"}

    assert manager.disable(package_id).state is PluginState.DISABLED
    assert get_capability(CAPABILITY_NAME) is None
    assert get_capability_record(CAPABILITY_NAME) is None
    manager.unload(package_id)
    _assert_no_worker_process()


def test_subprocess_declaration_requires_permission_and_leaves_no_contributions(tmp_path):
    package_id = "sub_contrib_denied"
    root = _write_plugin(tmp_path / "pkg", package_id, permissions=(), source=_SEARCH_SOURCE)
    manager = _manager()
    manager.register(root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    assert "extension.register" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None and status.state is PluginState.FAILED
    assert manager.extension_registry.list_contributions(SEARCH_POINT) == []
    _assert_no_worker_process()

    cap_id = "sub_contrib_cap_denied"
    cap_root = _write_plugin(tmp_path / "cap", cap_id, permissions=(), source=_CAPABILITY_SOURCE)
    manager.register(cap_root)
    with pytest.raises(PluginLoadError) as cap_exc:
        manager.enable(cap_id)
    assert "capability.register" in str(cap_exc.value)
    cap_status = manager.get(cap_id)
    assert cap_status is not None and cap_status.state is PluginState.FAILED
    assert get_capability(CAPABILITY_NAME) is None
    _assert_no_worker_process()


def test_subprocess_declaration_duplicate_between_on_load_and_on_enable_overrides(tmp_path):
    source = """
def on_load(ctx):
    return {
        "extensions": [
            {
                "point_id": "core.search.provider",
                "contribution_id": "acme.search",
                "handler": "search_v1",
            }
        ]
    }


def on_enable(ctx):
    return {
        "extensions": [
            {
                "point_id": "core.search.provider",
                "contribution_id": "acme.search",
                "handler": "search_v2",
            }
        ]
    }


def search_v1(query):
    return {"version": "v1", "query": query}


def search_v2(query):
    return {"version": "v2", "query": query}
"""
    package_id = "sub_contrib_override"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("extension.register",),
        source=source,
    )
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    report = manager.extension_registry.call(SEARCH_POINT, "hello")
    assert report.results == ({"version": "v1", "query": "hello"},)

    assert manager.enable(package_id).state is PluginState.ENABLED
    assert [item.contribution_id for item in manager.extension_registry.list_contributions(SEARCH_POINT)] == [
        "acme.search"
    ]
    report = manager.extension_registry.call(SEARCH_POINT, "hello")
    assert report.results == ({"version": "v2", "query": "hello"},)
    manager.unload(package_id)
    _assert_no_worker_process()


def test_subprocess_worker_exception_is_isolated_in_extension_report(tmp_path):
    broken_source = """
def on_enable(ctx):
    return {
        "extensions": [
            {
                "point_id": "core.search.provider",
                "contribution_id": "acme.broken",
                "handler": "broken",
                "priority": 1,
            }
        ]
    }


def broken(query):
    raise ValueError("search boom")
"""
    manager = _manager()
    broken_root = _write_plugin(
        tmp_path / "broken",
        "sub_contrib_broken",
        permissions=("extension.register",),
        source=broken_source,
    )
    healthy_root = _write_plugin(
        tmp_path / "healthy",
        "sub_contrib_healthy",
        permissions=("extension.register",),
        source=_SEARCH_SOURCE,
    )
    manager.register(broken_root)
    manager.register(healthy_root)
    assert manager.enable("sub_contrib_broken").state is PluginState.ENABLED
    assert manager.enable("sub_contrib_healthy").state is PluginState.ENABLED

    report = manager.extension_registry.call(SEARCH_POINT, "hello")
    assert report.degraded is True
    assert report.results == ({"query": "hello", "limit": 3, "length": 5},)
    assert len(report.failures) == 1
    failure = report.failures[0]
    assert failure.contribution_id == "acme.broken"
    assert "search boom" in failure.message

    # 失败只影响单个贡献，健康贡献与 worker 仍可继续调用
    report = manager.extension_registry.call(SEARCH_POINT, "again")
    assert report.results == ({"query": "again", "limit": 3, "length": 5},)
    manager.unload("sub_contrib_broken")
    manager.unload("sub_contrib_healthy")
    _assert_no_worker_process()


_EVENT_SOURCE = """
CALLS = []


def on_enable(ctx):
    return {
        "events": [
            {"event": "acme.demo", "handler": "on_demo", "priority": 5}
        ]
    }


def on_demo(event):
    CALLS.append(event)


def seen():
    return CALLS
"""

_MERGE_EVENT_SOURCE = """
CALLS = []


def on_load(ctx):
    return {
        "events": [
            {"event": "acme.merge", "handler": "on_load_event", "priority": 1}
        ]
    }


def on_enable(ctx):
    return {
        "events": [
            {"event": "acme.merge", "handler": "on_load_event", "priority": 1},
            {"event": "acme.extra", "handler": "on_extra", "priority": 0},
        ]
    }


def on_load_event(event):
    CALLS.append(["load", event["payload"]])


def on_extra(event):
    CALLS.append(["extra", event["payload"]])


def seen():
    return CALLS
"""

_OVERRIDE_EVENT_SOURCE = """
CALLS = []


def on_load(ctx):
    return {"events": [{"event": "acme.override", "handler": "handle_v1"}]}


def on_enable(ctx):
    return {"events": [{"event": "acme.override", "handler": "handle_v2"}]}


def handle_v1(event):
    CALLS.append("v1")


def handle_v2(event):
    CALLS.append("v2")


def seen():
    return CALLS
"""


def test_subprocess_event_declaration_registers_proxy_and_revokes_on_disable(tmp_path):
    package_id = "sub_contrib_event"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=_EVENT_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED

    handlers = list_event_handlers(DEMO_EVENT)
    assert len(handlers) == 1
    assert handlers[0].priority == 5
    assert handlers[0].handler.__name__ == "on_demo"
    assert manager.describe(package_id)["registered"]["events"] == 1

    assert emit_event(DEMO_EVENT, {"value": 42}, source="host") == 1
    record = manager._records[package_id]  # noqa: SLF001 测试直接核验 worker 内模块状态
    assert record.worker is not None
    assert record.worker.invoke("seen") == [
        {"name": "acme.demo", "payload": {"value": 42}, "version": "1", "source": "host"}
    ]

    assert manager.disable(package_id).state is PluginState.DISABLED
    assert list_event_handlers(DEMO_EVENT) == ()
    assert emit_event(DEMO_EVENT, {"value": 1}) == 0

    # 重新启用后重新注册代理，新 worker 可继续接收事件
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert len(list_event_handlers(DEMO_EVENT)) == 1
    assert emit_event(DEMO_EVENT, {"value": 7}) == 1
    record = manager._records[package_id]  # noqa: SLF001 测试直接核验 worker 内模块状态
    assert record.worker is not None
    assert record.worker.invoke("seen") == [
        {"name": "acme.demo", "payload": {"value": 7}, "version": "1", "source": ""}
    ]
    manager.unload(package_id)
    assert list_event_handlers(DEMO_EVENT) == ()
    _assert_no_worker_process()


def test_subprocess_event_declarations_merge_between_on_load_and_on_enable(tmp_path):
    package_id = "sub_contrib_event_merge"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=_MERGE_EVENT_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    assert [item.handler.__name__ for item in list_event_handlers("acme.merge")] == ["on_load_event"]
    assert list_event_handlers("acme.extra") == ()

    assert emit_event("acme.merge", {"value": 1}) == 1
    assert manager.enable(package_id).state is PluginState.ENABLED
    assert [item.handler.__name__ for item in list_event_handlers("acme.merge")] == ["on_load_event"]
    assert [item.handler.__name__ for item in list_event_handlers("acme.extra")] == ["on_extra"]

    assert emit_event("acme.merge", {"value": 2}) == 1
    assert emit_event("acme.extra", {"value": 3}) == 1
    record = manager._records[package_id]  # noqa: SLF001 测试直接核验 worker 内模块状态
    assert record.worker is not None
    assert record.worker.invoke("seen") == [
        ["load", {"value": 1}],
        ["load", {"value": 2}],
        ["extra", {"value": 3}],
    ]
    assert set(record.declared_events) == {"acme.merge", "acme.extra"}

    # 重复应用相同声明保持幂等，计数不增加
    counts = apply_declaration_payload(
        record,
        record.context,
        {
            "events": [
                {"event": "acme.merge", "handler": "on_load_event", "priority": 1},
                {"event": "acme.extra", "handler": "on_extra", "priority": 0},
            ]
        },
        stage="on_enable",
    )
    assert counts == {"extensions": 0, "capabilities": 0, "events": 0}
    manager.unload(package_id)
    assert list_event_handlers("acme.merge") == ()
    assert list_event_handlers("acme.extra") == ()
    _assert_no_worker_process()


def test_subprocess_event_declaration_on_enable_overrides_on_load_handler(tmp_path):
    package_id = "sub_contrib_event_override"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=_OVERRIDE_EVENT_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.load(package_id).state is PluginState.LOADED
    assert [item.handler.__name__ for item in list_event_handlers("acme.override")] == ["handle_v1"]
    assert emit_event("acme.override", {"value": 1}) == 1

    assert manager.enable(package_id).state is PluginState.ENABLED
    handlers = list_event_handlers("acme.override")
    assert [item.handler.__name__ for item in handlers] == ["handle_v2"]
    assert emit_event("acme.override", {"value": 2}) == 1
    record = manager._records[package_id]  # noqa: SLF001 测试直接核验 worker 内模块状态
    assert record.worker is not None
    assert record.worker.invoke("seen") == ["v1", "v2"]
    manager.unload(package_id)
    assert list_event_handlers("acme.override") == ()
    _assert_no_worker_process()


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (
            {
                "extensions": [
                    {"point_id": "core.search.provider", "contribution_id": "acme.search", "handler": "a"},
                    {"point_id": "core.search.provider", "contribution_id": "acme.search", "handler": "b"},
                ]
            },
            "声明冲突",
        ),
        (
            {
                "capabilities": [
                    {"name": "notification.channel.acme", "provider": "a"},
                    {"name": "notification.channel.acme", "provider": "b"},
                ]
            },
            "声明冲突",
        ),
        (
            {
                "events": [
                    {"event": "acme.demo", "handler": "on_a"},
                    {"event": "acme.demo", "handler": "on_b"},
                ]
            },
            "声明冲突",
        ),
    ],
)
def test_parse_contribution_declarations_rejects_duplicate_keys(payload, message):
    with pytest.raises(ValueError) as exc_info:
        parse_contribution_declarations("acme_duplicate", payload)
    assert message in str(exc_info.value)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"events": "bad"}, "声明字段 events 必须是数组"),
        ({"events": ["bad"]}, "events[0] 必须是对象"),
        ({"events": [{"handler": "on_demo"}]}, "events[0] 的 event 必须是非空字符串"),
        ({"events": [{"event": "acme.demo", "handler": "  "}]}, "events[0] 的 handler 必须是非空字符串"),
        (
            {"events": [{"event": "acme.demo", "handler": "on_demo", "priority": True}]},
            "events[0] 的 priority 必须是整数",
        ),
        (
            {"events": [{"event": "acme.demo", "handler": "on_demo", "priority": "1"}]},
            "events[0] 的 priority 必须是整数",
        ),
    ],
)
def test_parse_event_declarations_rejects_invalid_payload(payload, message):
    with pytest.raises(ValueError) as exc_info:
        parse_contribution_declarations("acme_invalid", payload)
    assert message in str(exc_info.value)


def test_parse_contribution_declarations_includes_events():
    extensions, capabilities, events = parse_contribution_declarations(
        "acme_parse",
        {"events": [{"event": "acme.demo", "handler": "on_demo", "priority": 3}]},
    )
    assert extensions == {}
    assert capabilities == {}
    assert events == {"acme.demo": {"event": "acme.demo", "handler": "on_demo", "priority": 3}}
    assert parse_contribution_declarations("acme_parse", None) == ({}, {}, {})


def test_subprocess_invalid_event_declaration_fails_enable(tmp_path):
    source = """
def on_enable(ctx):
    return {"events": [{"event": "acme.invalid", "handler": "on_invalid", "priority": "high"}]}


def on_invalid(event):
    return None
"""
    package_id = "sub_contrib_event_invalid"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=source,
    )
    manager = _manager()
    manager.register(root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    assert "priority 必须是整数" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None and status.state is PluginState.FAILED
    assert list_event_handlers("acme.invalid") == ()
    _assert_no_worker_process()


def test_subprocess_event_declaration_requires_permission(tmp_path):
    package_id = "sub_contrib_event_denied"
    root = _write_plugin(tmp_path / "pkg", package_id, permissions=(), source=_EVENT_SOURCE)
    manager = _manager()
    manager.register(root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    assert "event.subscribe" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None and status.state is PluginState.FAILED
    assert list_event_handlers(DEMO_EVENT) == ()
    _assert_no_worker_process()


def test_subprocess_duplicate_declaration_keys_fail_enable(tmp_path):
    source = """
def on_enable(ctx):
    return {
        "events": [
            {"event": "acme.dup", "handler": "first"},
            {"event": "acme.dup", "handler": "second"},
        ]
    }


def first(event):
    return None


def second(event):
    return None
"""
    package_id = "sub_contrib_duplicate"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=source,
    )
    manager = _manager()
    manager.register(root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    assert "声明冲突" in str(exc_info.value)
    status = manager.get(package_id)
    assert status is not None and status.state is PluginState.FAILED
    assert list_event_handlers("acme.dup") == ()
    _assert_no_worker_process()


def test_subprocess_event_delivery_relaunches_unavailable_worker(tmp_path):
    package_id = "sub_contrib_event_no_worker"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=_EVENT_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    received = []
    listener = received.append
    register_event_handler(DEMO_EVENT, listener, priority=0)

    record = manager._records[package_id]  # noqa: SLF001 测试模拟 worker 不可用后按需重拉
    old_info = manager.describe(package_id)["worker"]
    stop_record_worker(record, drop=True)
    assert record.worker is None

    # worker 不存活时事件代理按需单飞重拉 worker 并继续投递（事件不丢）
    assert emit_event(DEMO_EVENT, {"value": 1}) == 2
    assert [event.payload for event in received] == [{"value": 1}]
    info = manager.describe(package_id)["worker"]
    assert info["alive"] is True
    assert info["pid"] != old_info["pid"]
    assert manager.get(package_id).restart_count >= 1
    assert record.worker is not None and record.worker.alive
    assert record.worker.invoke("seen") == [
        {"name": "acme.demo", "payload": {"value": 1}, "version": "1", "source": ""}
    ]

    manager.unload(package_id)
    unregister_event_handler(DEMO_EVENT, listener)
    assert list_event_handlers(DEMO_EVENT) == ()
    _assert_no_worker_process()


def test_subprocess_event_delivery_isolates_failed_worker_relaunch(tmp_path):
    package_id = "sub_contrib_event_relaunch_fail"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=_EVENT_SOURCE,
    )
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    received = []
    listener = received.append
    register_event_handler(DEMO_EVENT, listener, priority=0)

    record = manager._records[package_id]  # noqa: SLF001 测试模拟重拉失败
    stop_record_worker(record, drop=True)
    (root / "plugin.py").unlink()
    assert emit_event(DEMO_EVENT, {"value": 1}) == 1
    assert [event.payload for event in received] == [{"value": 1}]
    assert not (record.worker is not None and getattr(record.worker, "alive", False))

    manager.unload(package_id)
    unregister_event_handler(DEMO_EVENT, listener)
    _assert_no_worker_process()


def test_subprocess_event_handler_exception_is_isolated(tmp_path):
    source = """
def on_enable(ctx):
    return {"events": [{"event": "acme.boom", "handler": "on_boom", "priority": 5}]}


def on_boom(event):
    raise ValueError("event boom")
"""
    package_id = "sub_contrib_event_boom"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("event.subscribe",),
        source=source,
    )
    manager = _manager()
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    received = []
    register_event_handler("acme.boom", received.append, priority=0)

    assert emit_event("acme.boom", {"value": 1}) == 1
    assert [event.payload for event in received] == [{"value": 1}]
    # 回调异常只影响单次投递，worker 仍存活，后续事件继续隔离失败
    assert emit_event("acme.boom", {"value": 2}) == 1
    assert [event.payload for event in received] == [{"value": 1}, {"value": 2}]
    record = manager._records[package_id]  # noqa: SLF001 测试核验 worker 存活
    assert record.worker is not None and record.worker.alive
    manager.unload(package_id)
    _assert_no_worker_process()
