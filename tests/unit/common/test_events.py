# -*- coding: utf-8 -*-
"""领域事件内核（common.core.events）单元测试。

覆盖订阅登记 / 优先级分发 / 元数据传递 / 异常隔离 / 注销与重置 /
名称与版本校验 / 重复订阅 fail-fast / 分发快照与并发语义。
"""

import logging
from concurrent.futures import ThreadPoolExecutor

import pytest

from common.core.events import (
    DomainEvent,
    EventHandlerRegistration,
    emit_event,
    list_event_handlers,
    register_event_handler,
    reset_event_handlers,
    unregister_event_handler,
)

EVENT_A = "unit.event.alpha"
EVENT_B = "unit.event.beta"


@pytest.fixture(autouse=True)
def _clean_events():
    yield
    reset_event_handlers(EVENT_A)
    reset_event_handlers(EVENT_B)
    reset_event_handlers("unit.event.unknown")


class TestEventRegistry:
    def test_emit_without_handlers_returns_zero(self):
        assert emit_event(EVENT_A, {"x": 1}) == 0

    def test_dispatch_passes_event_metadata(self):
        received: list[DomainEvent] = []
        register_event_handler(EVENT_A, received.append)

        delivered = emit_event(EVENT_A, {"id": 1}, version="2.0", source="unit")

        assert delivered == 1
        assert received == [DomainEvent(name=EVENT_A, payload={"id": 1}, version="2.0", source="unit")]

    def test_priority_then_registration_order(self):
        calls: list[str] = []
        register_event_handler(EVENT_A, lambda _e: calls.append("low"), priority=-1)
        register_event_handler(EVENT_A, lambda _e: calls.append("high-1"), priority=10)
        register_event_handler(EVENT_A, lambda _e: calls.append("mid"), priority=0)
        register_event_handler(EVENT_A, lambda _e: calls.append("high-2"), priority=10)

        assert emit_event(EVENT_A) == 4
        assert calls == ["high-1", "high-2", "mid", "low"]

    def test_handler_failure_isolated_and_logged(self, caplog):
        calls: list[str] = []

        def boom(_event):
            calls.append("boom")
            raise RuntimeError("handler failed")

        register_event_handler(EVENT_A, boom, priority=10)
        register_event_handler(EVENT_A, lambda _e: calls.append("after"))

        with caplog.at_level(logging.ERROR, logger="common.core.events"):
            assert emit_event(EVENT_A, "payload") == 1

        assert calls == ["boom", "after"]
        assert EVENT_A in caplog.text

    def test_duplicate_handler_fails_fast(self):
        def handler(_event):
            return None

        register_event_handler(EVENT_A, handler)
        with pytest.raises(ValueError, match="already registered"):
            register_event_handler(EVENT_A, handler)
        assert emit_event(EVENT_A) == 1

    def test_unregister_idempotent(self):
        def handler(_event):
            return None

        register_event_handler(EVENT_A, handler)
        assert unregister_event_handler(EVENT_A, handler) is True
        assert unregister_event_handler(EVENT_A, handler) is False
        assert emit_event(EVENT_A) == 0

    def test_list_event_handlers_sorted_and_filtered(self):
        def low(_event):
            return None

        def high(_event):
            return None

        register_event_handler(EVENT_A, low, priority=0)
        register_event_handler(EVENT_A, high, priority=5)
        register_event_handler(EVENT_B, high)

        registrations = list_event_handlers(EVENT_A)
        assert all(isinstance(item, EventHandlerRegistration) for item in registrations)
        assert [item.handler for item in registrations] == [high, low]
        assert [item.priority for item in registrations] == [5, 0]
        all_names = {item.name for item in list_event_handlers()}
        assert {EVENT_A, EVENT_B} <= all_names

    def test_reset_specific_and_all(self):
        register_event_handler(EVENT_A, lambda _e: None)
        register_event_handler(EVENT_B, lambda _e: None)
        reset_event_handlers(EVENT_A)
        assert emit_event(EVENT_A) == 0
        assert emit_event(EVENT_B) == 1
        reset_event_handlers()
        assert emit_event(EVENT_B) == 0

    def test_invalid_event_names_rejected(self):
        for bad in ("nodot", "Unit.event", "unit..event", "unit.event.", ".unit.event", "1unit.event", ""):
            with pytest.raises(ValueError, match="invalid"):
                register_event_handler(bad, lambda _e: None)
            with pytest.raises(ValueError, match="invalid"):
                emit_event(bad)

    def test_invalid_version_handler_and_priority_rejected(self):
        with pytest.raises(ValueError, match="version"):
            emit_event(EVENT_A, version="v1")
        with pytest.raises(TypeError, match="callable"):
            register_event_handler(EVENT_A, "not-callable")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="priority"):
            register_event_handler(EVENT_A, lambda _e: None, priority="high")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="priority"):
            register_event_handler(EVENT_A, lambda _e: None, priority=True)

    def test_dispatch_uses_snapshot_and_isolates_reentrant_changes(self):
        calls: list[str] = []

        def later(_event):
            calls.append("later")

        def first(_event):
            calls.append("first")
            unregister_event_handler(EVENT_A, later)
            register_event_handler(EVENT_A, lambda _e: calls.append("new"))

        register_event_handler(EVENT_A, first, priority=1)
        register_event_handler(EVENT_A, later, priority=0)

        assert emit_event(EVENT_A) == 2
        assert calls == ["first", "later"]
        assert emit_event(EVENT_A) == 2
        assert calls == ["first", "later", "first", "new"]

    def test_concurrent_emit_isolated(self):
        received: list[int] = []

        def collect(event: DomainEvent) -> None:
            received.append(int(event.payload))

        register_event_handler(EVENT_A, collect)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: emit_event(EVENT_A, i), range(40)))
        assert sorted(received) == list(range(40))
