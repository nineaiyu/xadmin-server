# -*- coding: utf-8 -*-
"""领域事件出箱（devtools.services.event_outbox）单测。

覆盖开关解析、入队归一化与幂等、分派成功 / 退避重试 / 死信与回放、
过期租约回收、无 handler 释放、DB 异常容错、自动分派节流与管理命令。
"""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, transaction
from django.test import TestCase
from django.utils import timezone

from common.core.events import (
    DomainEvent,
    emit_event,
    handler_identity,
    list_event_outboxes,
    register_event_handler,
    register_event_outbox,
    unregister_event_handler,
)
from devtools.models import DomainEventOutbox
from devtools.services import event_outbox

EVENT_OK = "test.outbox.ok"
EVENT_RETRY = "test.outbox.retry"
EVENT_DEAD = "test.outbox.dead"
EVENT_NONE = "test.outbox.nohandler"
EVENT_GHOST = "test.outbox.ghost"
EVENT_CMD = "test.outbox.cmd"


@pytest.fixture(autouse=True)
def _outbox_on(monkeypatch):
    """默认开启出箱（显式环境变量覆盖 pytest 关闭推断），并确保全局 sink 已登记。"""

    monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "1")
    if event_outbox.enqueue_domain_event not in list_event_outboxes():
        register_event_outbox(event_outbox.enqueue_domain_event)
    yield


@pytest.fixture
def handlers():
    registered: list[tuple[str, object]] = []

    def _add(name, handler):
        register_event_handler(name, handler)
        registered.append((name, handler))
        return handler

    yield _add
    for name, handler in registered:
        unregister_event_handler(name, handler)  # type: ignore[arg-type]


def _enqueue(
    name: str,
    payload=None,
    *,
    event_id: str | None = None,
    source: str = "unit",
) -> str:
    event_id = event_id or f"evt-{uuid4().hex}"
    # 测试默认处于 Django 事务块内：捕获并立即执行 on_commit 回调，让入箱行可见
    with TestCase.captureOnCommitCallbacks(execute=True):
        created = event_outbox.enqueue_domain_event(
            DomainEvent(
                name=name,
                payload=payload,
                version="1",
                source=source,
                event_id=event_id,
                occurred_at=datetime.now(UTC).isoformat(),
            )
        )
    assert created is True
    return event_id


def _run_command(*args: str):
    out, err = io.StringIO(), io.StringIO()
    try:
        call_command("xadmin_outbox", *args, stdout=out, stderr=err)
        code = 0
    except CommandError:
        code = 1
    return code, out.getvalue(), err.getvalue()


class TestSwitchParsing:
    def test_disabled_under_pytest_by_default(self, monkeypatch):
        monkeypatch.delenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, raising=False)
        assert event_outbox.event_outbox_enabled() is False

    def test_env_true_false_and_invalid_values(self, monkeypatch):
        for raw, expected in (("1", True), ("true", True), ("ON", True), ("0", False), ("false", False), ("no", False)):
            monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, raw)
            assert event_outbox.event_outbox_enabled() is expected
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "maybe")
        assert event_outbox.event_outbox_enabled() is False

    def test_settings_fallback_when_not_pytest(self, monkeypatch, settings):
        monkeypatch.delenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, raising=False)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        settings.XADMIN_EVENT_OUTBOX_ENABLED = "0"
        assert event_outbox.event_outbox_enabled() is False
        settings.XADMIN_EVENT_OUTBOX_ENABLED = "true"
        assert event_outbox.event_outbox_enabled() is True
        settings.XADMIN_EVENT_OUTBOX_ENABLED = False
        assert event_outbox.event_outbox_enabled() is False

    def test_numeric_env_parsing(self, monkeypatch):
        monkeypatch.delenv(event_outbox.EVENT_OUTBOX_MAX_ATTEMPTS_ENV, raising=False)
        assert event_outbox.event_outbox_max_attempts() == 5
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_MAX_ATTEMPTS_ENV, "7")
        assert event_outbox.event_outbox_max_attempts() == 7
        for bad in ("0", "-3", "abc"):
            monkeypatch.setenv(event_outbox.EVENT_OUTBOX_MAX_ATTEMPTS_ENV, bad)
            assert event_outbox.event_outbox_max_attempts() == 5
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_RETRY_BASE_ENV, "3")
        assert event_outbox.event_outbox_retry_base_seconds() == 3
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_LEASE_ENV, "0")
        assert event_outbox.event_outbox_lease_seconds() == 300


class TestEnqueue:
    @pytest.mark.django_db
    def test_emit_event_persists_row(self, handlers):
        received: list[DomainEvent] = []
        handler = handlers(EVENT_OK, received.append)

        with TestCase.captureOnCommitCallbacks(execute=True):
            emit_event(EVENT_OK, {"a": 1}, source="unit", event_id="evt-emit-1")

        row = DomainEventOutbox.objects.get(event_id="evt-emit-1")
        assert row.name == EVENT_OK
        assert row.payload == {"a": 1}
        assert row.source == "unit"
        # 本地订阅方已同步处理成功：入箱即 delivered 并记录已处理身份，出箱分派不再重复投递
        assert row.status == DomainEventOutbox.Status.DELIVERED
        assert row.delivered_handlers == [handler_identity(handler)]
        assert row.failed_handlers == []
        assert row.delivered_at is not None
        assert row.attempts == 0
        assert row.max_attempts == 5
        assert row.next_retry_at is None
        assert len(received) == 1

    @pytest.mark.django_db
    def test_non_json_payload_degrades_safely(self):
        _enqueue(EVENT_OK, object(), event_id="evt-object")
        loop: list[object] = []
        loop.append(loop)
        _enqueue(EVENT_OK, loop, event_id="evt-circular")

        object_row = DomainEventOutbox.objects.get(event_id="evt-object")
        assert isinstance(object_row.payload, str)
        circular_row = DomainEventOutbox.objects.get(event_id="evt-circular")
        assert isinstance(circular_row.payload, dict)
        assert "__repr__" in circular_row.payload

    @pytest.mark.django_db(transaction=True)
    def test_duplicate_event_id_is_idempotent(self):
        event = DomainEvent(name=EVENT_OK, payload={"n": 1}, event_id="evt-dup")
        assert event_outbox.enqueue_domain_event(event) is True
        assert event_outbox.enqueue_domain_event(event) is False
        assert DomainEventOutbox.objects.filter(event_id="evt-dup").count() == 1

    @pytest.mark.django_db
    def test_disabled_does_not_write_row(self, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "0")
        emit_event(EVENT_OK, {"a": 1}, event_id="evt-off")
        assert not DomainEventOutbox.objects.filter(event_id="evt-off").exists()

    @pytest.mark.django_db(transaction=True)
    def test_enqueue_db_failure_returns_false(self, monkeypatch):
        class _BrokenObjects:
            def get_or_create(self, **_kwargs):
                raise OperationalError("no such table")

        class _BrokenModel:
            objects = _BrokenObjects()
            Status = DomainEventOutbox.Status

        monkeypatch.setattr(event_outbox, "_get_outbox_model", lambda: _BrokenModel)
        assert event_outbox.enqueue_domain_event(DomainEvent(name=EVENT_OK, event_id="evt-broken")) is False
        stats = event_outbox.outbox_enqueue_failure_stats()
        assert stats["failures"] >= 1
        assert stats["last_event_id"] == "evt-broken"
        assert "no such table" in stats["last_error"]

    @pytest.mark.django_db
    def test_transaction_rollback_leaves_no_outbox_row(self, handlers):
        handlers(EVENT_OK, lambda _event: None)
        with pytest.raises(RuntimeError, match="rollback boom"):
            with transaction.atomic():
                emit_event(EVENT_OK, {"a": 1}, source="unit", event_id="evt-rollback")
                assert not DomainEventOutbox.objects.filter(event_id="evt-rollback").exists()
                raise RuntimeError("rollback boom")
        assert not DomainEventOutbox.objects.filter(event_id="evt-rollback").exists()

    @pytest.mark.django_db(transaction=True)
    def test_transaction_commit_persists_outbox_row(self, handlers):
        handlers(EVENT_OK, lambda _event: None)
        with transaction.atomic():
            emit_event(EVENT_OK, {"a": 1}, source="unit", event_id="evt-commit")
            assert not DomainEventOutbox.objects.filter(event_id="evt-commit").exists()
        row = DomainEventOutbox.objects.get(event_id="evt-commit")
        assert row.name == EVENT_OK and row.source == "unit"

    @pytest.mark.django_db(transaction=True)
    def test_non_transaction_enqueue_writes_immediately(self):
        created = event_outbox.enqueue_domain_event(
            DomainEvent(name=EVENT_OK, payload={"n": 1}, event_id="evt-immediate")
        )
        assert created is True
        assert DomainEventOutbox.objects.filter(event_id="evt-immediate").exists()

    @pytest.mark.django_db
    def test_enqueue_failure_stats_and_warning_do_not_block_local_dispatch(self, handlers, monkeypatch, caplog):
        received: list[DomainEvent] = []
        handlers(EVENT_OK, received.append)

        class _BrokenObjects:
            def get_or_create(self, **_kwargs):
                raise OperationalError("outbox down")

        class _BrokenModel:
            objects = _BrokenObjects()
            Status = DomainEventOutbox.Status

        monkeypatch.setattr(event_outbox, "_get_outbox_model", lambda: _BrokenModel)
        with caplog.at_level(logging.WARNING, logger="devtools.services.event_outbox"):
            with TestCase.captureOnCommitCallbacks(execute=True):
                delivered = emit_event(EVENT_OK, {"secret": "s3cr3t"}, source="unit-src", event_id="evt-fail-1")
        assert delivered == 1 and len(received) == 1
        stats = event_outbox.outbox_enqueue_failure_stats()
        assert stats["failures"] >= 1
        assert stats["last_event_id"] == "evt-fail-1"
        assert "outbox down" in stats["last_error"]
        assert "evt-fail-1" in caplog.text and EVENT_OK in caplog.text and "unit-src" in caplog.text
        assert "s3cr3t" not in caplog.text


class TestDispatch:
    @pytest.mark.django_db
    def test_dispatch_delivers_and_marks_delivered(self, handlers):
        received: list[DomainEvent] = []
        handlers(EVENT_OK, received.append)
        event_id = _enqueue(EVENT_OK, {"a": 1}, event_id="evt-ok")
        t0 = timezone.now() + timedelta(seconds=10)

        stats = event_outbox.dispatch_outbox(now=t0)

        assert stats["ok"] is True
        assert stats["claimed"] == 1 and stats["delivered"] == 1 and stats["failed"] == 0
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.DELIVERED
        assert row.delivered_at is not None
        assert row.last_error == ""
        assert row.attempts == 1
        assert len(received) == 1 and received[0].event_id == event_id
        assert received[0].payload == {"a": 1} and received[0].occurred_at

        second = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=1))
        assert second["claimed"] == 0
        assert len(received) == 1

    @pytest.mark.django_db
    def test_row_without_local_handler_stays_pending(self, handlers):
        event_id = _enqueue(EVENT_NONE, {"n": 1})
        t0 = timezone.now() + timedelta(seconds=10)

        stats = event_outbox.dispatch_outbox(now=t0)

        assert stats["claimed"] == 0
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.PENDING
        assert row.attempts == 0

        received: list[DomainEvent] = []
        handlers(EVENT_NONE, received.append)
        stats2 = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=1))
        assert stats2["delivered"] == 1
        assert len(received) == 1

    @pytest.mark.django_db
    def test_retry_backoff_then_success(self, handlers, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_RETRY_BASE_ENV, "5")
        should_fail = [True, True]
        received: list[DomainEvent] = []

        def flaky(event):
            if should_fail:
                should_fail.pop(0)
                raise RuntimeError("transient boom")
            received.append(event)

        handlers(EVENT_RETRY, flaky)
        event_id = _enqueue(EVENT_RETRY, {"n": 2})
        t0 = timezone.now() + timedelta(seconds=10)

        first = event_outbox.dispatch_outbox(now=t0)
        assert first["failed"] == 1 and first["dead"] == 0
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.PENDING
        assert row.attempts == 1
        assert row.next_retry_at == t0 + timedelta(seconds=5)
        assert "transient boom" in row.last_error

        early = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=4))
        assert early["claimed"] == 0

        second = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=5))
        assert second["failed"] == 1
        row.refresh_from_db()
        assert row.attempts == 2
        assert row.next_retry_at == t0 + timedelta(seconds=15)
        assert row.status == DomainEventOutbox.Status.PENDING

        third = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=15))
        assert third["delivered"] == 1
        row.refresh_from_db()
        assert row.status == DomainEventOutbox.Status.DELIVERED
        assert row.attempts == 3
        assert row.last_error == ""
        assert row.delivered_at == t0 + timedelta(seconds=15)
        assert len(received) == 1

    @pytest.mark.django_db
    def test_dead_letter_and_replay(self, handlers, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_MAX_ATTEMPTS_ENV, "2")
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_RETRY_BASE_ENV, "1")
        failing = [True]
        received: list[DomainEvent] = []

        def handler(event):
            if failing[0]:
                raise RuntimeError("always boom")
            received.append(event)

        handlers(EVENT_DEAD, handler)
        event_id = _enqueue(EVENT_DEAD, {"n": 3})
        t0 = timezone.now() + timedelta(seconds=10)

        first = event_outbox.dispatch_outbox(now=t0)
        assert first["failed"] == 1 and first["dead"] == 0
        second = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=2))
        assert second["failed"] == 1 and second["dead"] == 1

        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.DEAD
        assert row.attempts == 2 and row.max_attempts == 2
        assert "always boom" in row.last_error and row.next_retry_at is None
        dead_ids = [item["event_id"] for item in event_outbox.list_dead_letters()]
        assert dead_ids == [event_id]

        failing[0] = False
        assert event_outbox.replay_dead_letter(event_id) is True
        row.refresh_from_db()
        assert row.status == DomainEventOutbox.Status.PENDING
        assert row.attempts == 0 and row.last_error == "" and row.delivered_at is None
        assert event_outbox.replay_dead_letter(event_id) is False
        assert event_outbox.replay_dead_letter("evt-missing") is False

        stats = event_outbox.dispatch_outbox(now=t0 + timedelta(seconds=3))
        assert stats["delivered"] == 1
        row.refresh_from_db()
        assert row.status == DomainEventOutbox.Status.DELIVERED
        assert len(received) == 1

    @pytest.mark.django_db
    def test_expired_processing_lease_is_reclaimed(self, handlers):
        received: list[DomainEvent] = []
        handlers(EVENT_OK, received.append)
        event_id = _enqueue(EVENT_OK, {"n": 4})
        old = timezone.now() - timedelta(seconds=600)
        DomainEventOutbox.objects.filter(event_id=event_id).update(
            status=DomainEventOutbox.Status.PROCESSING,
            attempts=1,
            updated_at=old,
        )
        t0 = timezone.now() + timedelta(seconds=10)

        stats = event_outbox.dispatch_outbox(now=t0)

        assert stats["lease_reclaimed"] == 1
        assert stats["claimed"] == 1 and stats["delivered"] == 1
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.DELIVERED
        assert row.attempts == 2
        assert len(received) == 1

    @pytest.mark.django_db
    def test_handler_disappeared_after_claim_releases_row(self, monkeypatch):
        """领取后、分发前订阅方被撤销：行原样释放（尝试次数归还），不计投递也不计失败."""

        event_id = _enqueue(EVENT_GHOST, {"n": 5})
        received: list[DomainEvent] = []

        def ghost(event: DomainEvent) -> None:
            received.append(event)

        register_event_handler(EVENT_GHOST, ghost)
        real_dispatch = event_outbox.dispatch_event

        def _vanished(event, **kwargs):
            unregister_event_handler(EVENT_GHOST, ghost)
            return real_dispatch(event, **kwargs)

        monkeypatch.setattr(event_outbox, "dispatch_event", _vanished)
        t0 = timezone.now() + timedelta(seconds=10)

        stats = event_outbox.dispatch_outbox(now=t0)

        assert stats["claimed"] == 1
        assert stats["delivered"] == 0 and stats["failed"] == 0
        assert stats["skipped_no_handlers"] == 1 and stats["pending_released"] == 1
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.PENDING
        assert row.attempts == 0
        assert received == []

    @pytest.mark.django_db
    def test_dispatch_db_error_returns_stats_without_raising(self, monkeypatch, handlers):
        handlers(EVENT_OK, lambda _event: None)

        class _BrokenManager:
            def filter(self, *_args, **_kwargs):
                raise OperationalError("no such table")

        class _BrokenModel:
            objects = _BrokenManager()
            Status = DomainEventOutbox.Status

        monkeypatch.setattr(event_outbox, "_get_outbox_model", lambda: _BrokenModel)

        stats = event_outbox.dispatch_outbox()

        assert stats["ok"] is False
        assert stats["claimed"] == 0
        assert stats["errors"]

    @pytest.mark.django_db
    def test_maybe_dispatch_respects_throttle(self, handlers):
        received: list[DomainEvent] = []
        handlers(EVENT_OK, received.append)
        _enqueue(EVENT_OK, {"n": 6})

        stats = event_outbox.maybe_dispatch_outbox(limit=20)

        assert stats is not None and stats["delivered"] == 1
        assert len(received) == 1
        assert event_outbox.maybe_dispatch_outbox(limit=20) is None

    @pytest.mark.django_db
    def test_disabled_dispatch_returns_disabled_stats(self, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "0")

        stats = event_outbox.dispatch_outbox()

        assert stats["ok"] is False and stats["disabled"] is True
        assert stats["claimed"] == 0


class TestOutboxCommand:
    @pytest.mark.django_db
    def test_dispatch_and_list_json(self, handlers):
        received: list[DomainEvent] = []
        handlers(EVENT_CMD, received.append)
        event_id = _enqueue(EVENT_CMD, {"n": 7})

        code, out, _err = _run_command("dispatch", "--json")
        assert code == 0
        payload = json.loads(out)
        assert payload["ok"] is True and payload["delivered"] == 1
        assert len(received) == 1

        code, out, _err = _run_command("list", "--status", "delivered", "--json")
        assert code == 0
        payload = json.loads(out)
        assert payload["ok"] is True
        assert [item["event_id"] for item in payload["items"]] == [event_id]
        assert payload["items"][0]["status"] == "delivered"

    @pytest.mark.django_db
    def test_dead_letters_and_replay_json(self):
        event_id = _enqueue(EVENT_CMD, {"n": 8}, event_id="evt-cmd-dead")
        DomainEventOutbox.objects.filter(event_id=event_id).update(
            status=DomainEventOutbox.Status.DEAD,
            attempts=5,
            max_attempts=5,
            last_error="boom",
        )

        code, out, _err = _run_command("dead-letters", "--json")
        assert code == 0
        payload = json.loads(out)
        assert [item["event_id"] for item in payload["items"]] == [event_id]

        code, out, _err = _run_command("replay", event_id, "--json")
        assert code == 0
        payload = json.loads(out)
        assert payload == {"ok": True, "event_id": event_id, "replayed": True}
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.PENDING
        assert row.attempts == 0 and row.last_error == ""

        code, out, _err = _run_command("replay", "evt-not-exist", "--json")
        assert code == 1
        payload = json.loads(out)
        assert payload["ok"] is False and payload["replayed"] is False


class TestOutboxCommandLoop:
    def test_dispatch_loop_stops_cleanly_on_keyboard_interrupt(self, monkeypatch):
        calls = {"count": 0}

        def fake_dispatch(limit=100, **_kwargs):
            calls["count"] += 1
            if calls["count"] >= 2:
                raise KeyboardInterrupt
            return {"ok": True, "disabled": False, "claimed": 1, "delivered": 1, "failed": 0, "dead": 0}

        monkeypatch.setattr(event_outbox, "dispatch_outbox", fake_dispatch)
        monkeypatch.setattr("devtools.management.commands.xadmin_outbox._wait_for_stop", lambda _stop, _seconds: False)

        code, out, _err = _run_command("dispatch", "--loop", "--interval", "0.1", "--limit", "5", "--json")

        assert code == 0
        lines = [json.loads(line) for line in out.splitlines() if line.strip()]
        assert lines[0]["delivered"] == 1
        summary = lines[-1]
        assert summary["loop"] is True and summary["stopped"] is True
        assert summary["iterations"] == 1
        assert summary["totals"]["delivered"] == 1
        assert calls["count"] == 2

    def test_dispatch_loop_exits_when_outbox_disabled(self, monkeypatch):
        calls = {"count": 0}

        def fake_dispatch(limit=100, **_kwargs):
            calls["count"] += 1
            return {"ok": False, "disabled": True, "claimed": 0, "delivered": 0, "failed": 0, "dead": 0}

        monkeypatch.setattr(event_outbox, "dispatch_outbox", fake_dispatch)

        code, out, _err = _run_command("dispatch", "--loop", "--json")

        assert code == 0
        assert calls["count"] == 1
        lines = [json.loads(line) for line in out.splitlines() if line.strip()]
        summary = lines[-1]
        assert summary["iterations"] == 1 and summary["stopped"] is False

    def test_dispatch_loop_human_output_summary(self, monkeypatch):
        calls = {"count": 0}

        def fake_dispatch(limit=100, **_kwargs):
            calls["count"] += 1
            if calls["count"] > 1:
                raise KeyboardInterrupt
            return {"ok": True, "claimed": 2, "delivered": 2, "failed": 0, "dead": 0}

        monkeypatch.setattr(event_outbox, "dispatch_outbox", fake_dispatch)
        monkeypatch.setattr("devtools.management.commands.xadmin_outbox._wait_for_stop", lambda _stop, _seconds: False)

        code, out, _err = _run_command("dispatch", "--loop")

        assert code == 0
        assert "[1] claimed=2 delivered=2" in out
        assert "loop stopped: iterations=1" in out
