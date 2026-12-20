# -*- coding: utf-8 -*-
"""领域事件内核出箱扩展（common.core.events）单元测试。

覆盖 outbox sink 注册 / 注销 / 重置、无本地订阅仍调用 sink、sink 异常隔离、
事件元数据（event_id / occurred_at）、结构化分发报告与既有相等语义兼容。
"""

import logging

import pytest

from common.core.events import (
    DomainEvent,
    EventDispatchReport,
    dispatch_event,
    emit_event,
    handler_identity,
    list_event_handlers,
    list_event_outboxes,
    register_event_handler,
    register_event_outbox,
    reset_event_handlers,
    reset_event_outboxes,
    unregister_event_handler,
    unregister_event_outbox,
)

EVENT_A = "unit.outbox.alpha"
EVENT_B = "unit.outbox.beta"


@pytest.fixture(autouse=True)
def _clean_events():
    existing_outboxes = list_event_outboxes()
    yield
    reset_event_handlers(EVENT_A)
    reset_event_handlers(EVENT_B)
    reset_event_outboxes()
    for sink in existing_outboxes:
        try:
            register_event_outbox(sink)
        except ValueError:
            continue


class TestOutboxRegistry:
    def test_register_list_unregister_and_reset(self):
        calls: list[DomainEvent] = []

        def sink(event):
            calls.append(event)

        assert register_event_outbox(sink) is sink
        assert sink in list_event_outboxes()
        with pytest.raises(ValueError, match="already registered"):
            register_event_outbox(sink)
        assert unregister_event_outbox(sink) is True
        assert unregister_event_outbox(sink) is False
        assert sink not in list_event_outboxes()

        register_event_outbox(sink)
        reset_event_outboxes()
        assert list_event_outboxes() == ()

    def test_register_rejects_non_callable(self):
        with pytest.raises(TypeError, match="callable"):
            register_event_outbox("not-callable")  # type: ignore[arg-type]


class TestEmitWithOutbox:
    def test_emit_without_local_handlers_still_invokes_sink(self):
        received: list[DomainEvent] = []
        register_event_outbox(received.append)

        delivered = emit_event(EVENT_A, {"x": 1}, version="2.0", source="unit", event_id="evt-fixed")

        assert delivered == 0
        assert len(received) == 1
        event = received[0]
        assert event.name == EVENT_A
        assert event.payload == {"x": 1}
        assert event.version == "2.0"
        assert event.source == "unit"
        assert event.event_id == "evt-fixed"
        assert event.occurred_at

    def test_emit_generates_event_id_when_missing(self):
        received: list[DomainEvent] = []
        register_event_outbox(received.append)

        emit_event(EVENT_A)
        emit_event(EVENT_A)

        assert len(received) == 2
        assert received[0].event_id and received[1].event_id
        assert received[0].event_id != received[1].event_id

    def test_sink_failure_isolated_from_local_handlers(self, caplog):
        calls: list[str] = []
        local: list[DomainEvent] = []

        def bad_sink(_event):
            calls.append("bad")
            raise RuntimeError("sink boom")

        register_event_outbox(bad_sink)
        register_event_outbox(lambda _event: calls.append("good"))
        register_event_handler(EVENT_A, local.append)

        with caplog.at_level(logging.ERROR, logger="common.core.events"):
            delivered = emit_event(EVENT_A, {"ok": True})

        assert delivered == 1
        assert calls == ["bad", "good"]
        assert local and local[0].name == EVENT_A
        assert EVENT_A in caplog.text

    def test_event_equality_ignores_outbox_metadata(self):
        left = DomainEvent(name=EVENT_A, payload={"id": 1}, version="2.0", source="unit")
        right = DomainEvent(
            name=EVENT_A,
            payload={"id": 1},
            version="2.0",
            source="unit",
            event_id="evt-other",
            occurred_at="2026-01-01T00:00:00+00:00",
        )
        assert left == right


class TestEmitOrder:
    """``emit_event`` 先本地同步分发、再把事件与分发报告交给出箱 sink（按订阅方恰好一次的前提）."""

    def test_local_subscribers_run_before_sinks_and_sink_receives_report(self):
        order: list[str] = []
        reports: list[EventDispatchReport] = []

        def handler(_event):
            order.append("local")

        def sink(event, report):
            order.append("sink")
            reports.append(report)

        register_event_handler(EVENT_A, handler)
        register_event_outbox(sink)

        assert emit_event(EVENT_A, {"n": 1}) == 1

        assert order == ["local", "sink"]
        assert reports == [
            EventDispatchReport(delivered=1, failed=0, errors=(), delivered_handlers=(handler_identity(handler),))
        ]

    def test_single_argument_sink_is_still_supported(self):
        received: list[DomainEvent] = []
        register_event_outbox(received.append)
        register_event_handler(EVENT_A, lambda _event: None)

        assert emit_event(EVENT_A) == 1
        assert len(received) == 1 and received[0].name == EVENT_A

    def test_sink_report_reflects_local_failures_and_zero_subscribers(self):
        reports: list[EventDispatchReport] = []

        def sink(_event, report):
            reports.append(report)

        def boom(_event):
            raise RuntimeError("local boom")

        register_event_outbox(sink)
        register_event_handler(EVENT_A, boom)
        register_event_handler(EVENT_B, lambda _event: None)

        assert emit_event(EVENT_A) == 0
        assert emit_event("unit.outbox.nobody") == 0

        assert reports[0].failed == 1 and reports[0].delivered_handlers == ()
        assert reports[1].delivered == 0 and reports[1].failed == 0

    def test_sandboxed_plugin_handler_failure_reaches_sink_report(self):
        from common.core.package import PackageManifest, SandboxDeclaration
        from common.core.plugin.context import create_plugin_context

        context = create_plugin_context(
            PackageManifest(
                id="acme_outbox",
                name="Acme Outbox",
                version="1.0.0",
                kind="third-party",
                permissions=("event.subscribe", "data.read"),
                sandbox=SandboxDeclaration(),
                root=None,
            )
        )
        reports: list[EventDispatchReport] = []
        register_event_outbox(lambda _event, report: reports.append(report))
        context.on_event(
            "unit.outbox.plugin",
            lambda _event: __import__(
                "common.core.plugin.permissions", fromlist=["require_permission"]
            ).require_permission("data.write"),
        )
        try:
            assert emit_event("unit.outbox.plugin") == 0
        finally:
            context.cleanup()
            reset_event_handlers("unit.outbox.plugin")

        assert reports[0].failed == 1 and reports[0].delivered_handlers == ()
        assert "XADM-PKG-410" in reports[0].errors[0]


class TestDispatchEvent:
    def test_dispatch_report_counts_and_isolates_failures(self):
        delivered: list[DomainEvent] = []

        def boom(_event):
            raise RuntimeError("handler boom")

        register_event_handler(EVENT_A, boom, priority=10)
        register_event_handler(EVENT_A, delivered.append)

        report = dispatch_event(DomainEvent(name=EVENT_A, payload={"n": 1}))

        assert isinstance(report, EventDispatchReport)
        assert report.delivered == 1
        assert report.failed == 1
        assert len(report.errors) == 1 and "handler boom" in report.errors[0]
        assert len(delivered) == 1

    def test_dispatch_event_does_not_trigger_outbox_sinks(self):
        sink_calls: list[DomainEvent] = []
        register_event_outbox(sink_calls.append)
        register_event_handler(EVENT_A, lambda _event: None)

        report = dispatch_event(DomainEvent(name=EVENT_A))

        assert report.delivered == 1
        assert report.failed == 0
        assert sink_calls == []

    def test_dispatch_empty_report(self):
        report = dispatch_event(DomainEvent(name=EVENT_B))
        assert report == EventDispatchReport(delivered=0, failed=0, errors=())
        assert list_event_handlers(EVENT_B) == ()
        assert unregister_event_handler(EVENT_B, lambda _event: None) is False
