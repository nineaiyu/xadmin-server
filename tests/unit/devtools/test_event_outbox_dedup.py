# -*- coding: utf-8 -*-
"""领域事件出箱按「(事件, 订阅方) 恰好一次」去重（PM-58）.

复现生产默认路径：出箱开启 + sink 已登记，经 ``emit_event`` 发布后再 ``dispatch_outbox()``。
覆盖单进程不重复、本地失败只重试失败订阅方、不同进程订阅方集合不同时各自投递、
另一进程仍有订阅方欠重试时不提前终结、已投递行的跨进程补投窗口、
真实子进程下身份跨进程一致，以及领取 / 释放的围栏语义。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from common.core.events import (
    emit_event,
    event_handler_identities,
    handler_identity,
    list_event_outboxes,
    register_event_handler,
    register_event_outbox,
    unregister_event_handler,
)
from devtools.models import DomainEventOutbox
from devtools.services import event_outbox
from devtools.services import event_outbox_fencing as fencing
from tests.unit.devtools import _outbox_subscriber_handlers as subscriber_module

PROJECT_ROOT = Path(__file__).resolve().parents[3]
EVENT = "test.outbox.dedup"
STOCK_EVENT = "test.outbox.dedup.stock"
DELIVERED = DomainEventOutbox.Status.DELIVERED
PENDING = DomainEventOutbox.Status.PENDING
PROCESSING = DomainEventOutbox.Status.PROCESSING
OTHER_IDENTITY = "other_pkg:on_event"


@pytest.fixture(autouse=True)
def _outbox_on(monkeypatch):
    """显式开启出箱（覆盖 pytest 默认关闭）并登记生产 sink，走生产默认入箱路径."""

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


def _emit(event_id: str, payload=None, name: str = EVENT) -> int:
    # 测试默认处于 Django 事务块内：立即执行 on_commit 回调，让入箱行可见
    with TestCase.captureOnCommitCallbacks(execute=True):
        return emit_event(name, payload, source="unit", event_id=event_id)


def _dispatch(seconds: float = 5.0) -> dict:
    return event_outbox.dispatch_outbox(limit=20, now=timezone.now() + timedelta(seconds=seconds))


def _foreign_delivered(event_id: str, *, created_at=None) -> DomainEventOutbox:
    """构造「另一进程发出并已投递、已处理集合不含本进程订阅方」的行."""

    now = timezone.now()
    row = DomainEventOutbox.objects.create(
        event_id=event_id,
        name=EVENT,
        source="other",
        payload={"n": 6},
        status=DELIVERED,
        delivered_handlers=[OTHER_IDENTITY],
        delivered_at=now,
    )
    if created_at is not None:
        DomainEventOutbox.objects.filter(pk=row.pk).update(created_at=created_at)
    row.refresh_from_db()
    return row


class TestExactlyOncePerSubscriber:
    @pytest.mark.django_db
    def test_emit_then_dispatch_calls_each_subscriber_exactly_once(self, handlers):
        received: list[str] = []

        def ok(event):
            received.append(event.event_id)

        def second(event):
            received.append(f"second:{event.event_id}")

        handlers(EVENT, ok)
        handlers(EVENT, second)
        assert _emit("evt-dedup-once", {"n": 1}) == 2
        assert len(received) == 2

        # 出箱分派若干轮：同一订阅方对同一事件仍只被调用一次
        rounds = [_dispatch() for _ in range(3)]
        assert len(received) == 2
        assert [stats["claimed"] for stats in rounds] == [0, 0, 0]

        row = DomainEventOutbox.objects.get(event_id="evt-dedup-once")
        assert row.status == DELIVERED
        assert row.delivered_at is not None
        assert row.delivered_handlers == [handler_identity(ok), handler_identity(second)]
        assert row.failed_handlers == [] and row.last_error == ""

    @pytest.mark.django_db
    def test_local_failure_keeps_row_pending_and_retries_only_failed_subscriber(self, handlers):
        ok_calls: list[str] = []
        bad_calls: list[str] = []
        failing = {"now": True}

        def ok(event):
            ok_calls.append(event.event_id)

        def flaky(event):
            bad_calls.append(event.event_id)
            if failing["now"]:
                raise RuntimeError("flaky boom")

        first, second = handlers(EVENT, ok), handlers(EVENT, flaky)
        assert _emit("evt-dedup-retry", {"n": 2}) == 1
        assert len(ok_calls) == 1 and len(bad_calls) == 1

        row = DomainEventOutbox.objects.get(event_id="evt-dedup-retry")
        assert row.status == PENDING
        assert row.delivered_handlers == [handler_identity(first)]
        assert row.failed_handlers == [handler_identity(second)]
        assert row.attempts == 0 and "flaky boom" in row.last_error

        failing["now"] = False
        stats = _dispatch()

        assert stats["claimed"] == 1 and stats["delivered"] == 1 and stats["failed"] == 0
        assert len(ok_calls) == 1, "已成功处理过的订阅方不得再被调用"
        assert len(bad_calls) == 2
        row.refresh_from_db()
        assert row.status == DELIVERED
        assert row.delivered_handlers == [handler_identity(first), handler_identity(second)]
        assert row.failed_handlers == [] and row.last_error == ""
        assert _dispatch()["claimed"] == 0
        assert len(bad_calls) == 2

    @pytest.mark.django_db
    def test_failed_retry_exhausts_into_dead_letter_without_recalling_succeeded(self, handlers, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_MAX_ATTEMPTS_ENV, "2")
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_RETRY_BASE_ENV, "1")
        ok_calls: list[str] = []

        def ok(event):
            ok_calls.append(event.event_id)

        def always(_event):
            raise RuntimeError("always boom")

        first, second = handlers(EVENT, ok), handlers(EVENT, always)
        _emit("evt-dedup-dead", {"n": 3})

        first_round = _dispatch()
        assert first_round["failed"] == 1 and first_round["dead"] == 0
        second_round = _dispatch(seconds=7.0)
        assert second_round["failed"] == 1 and second_round["dead"] == 1
        assert len(ok_calls) == 1
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-dead")
        assert row.status == DomainEventOutbox.Status.DEAD
        assert row.delivered_handlers == [handler_identity(first)]
        assert row.failed_handlers == [handler_identity(second)]

    @pytest.mark.django_db
    def test_event_without_any_subscriber_stays_pending_until_one_appears(self, handlers):
        assert _emit("evt-dedup-lonely", name="test.outbox.dedup.nobody") == 0
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-lonely")
        assert row.status == PENDING and row.delivered_handlers == [] and row.delivered_at is None
        assert _dispatch()["claimed"] == 0

        received: list[str] = []

        def late(event):
            received.append(event.event_id)

        handlers("test.outbox.dedup.nobody", late)

        stats = _dispatch()
        assert stats["claimed"] == 1 and stats["delivered"] == 1
        assert received == ["evt-dedup-lonely"]
        row.refresh_from_db()
        assert row.status == DELIVERED and row.delivered_handlers == [handler_identity(late)]

    @pytest.mark.django_db
    def test_subscriber_missing_from_emitting_process_is_completed_by_other_process(self, handlers):
        """模拟两个进程订阅方集合不同：A 发事件（只有 a），B 只注册了 b."""

        a_calls: list[str] = []
        b_calls: list[str] = []

        def handler_a(event):
            a_calls.append(event.event_id)

        def handler_b(event):
            b_calls.append(event.event_id)

        handlers(EVENT, handler_a)
        assert _emit("evt-dedup-two-processes", {"n": 4}) == 1
        unregister_event_handler(EVENT, handler_a)
        handlers(EVENT, handler_b)

        stats = _dispatch()

        assert stats["claimed"] == 1 and stats["merged"] == 1
        assert a_calls == ["evt-dedup-two-processes"] and b_calls == ["evt-dedup-two-processes"]
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-two-processes")
        assert row.status == DELIVERED
        assert row.delivered_handlers == [handler_identity(handler_a), handler_identity(handler_b)]
        assert _dispatch()["claimed"] == 0
        assert b_calls == ["evt-dedup-two-processes"]

    @pytest.mark.django_db
    def test_other_process_merge_does_not_finalize_row_while_a_subscriber_owes_a_retry(self, handlers):
        """A 有失败订阅方待重试；B 先补投自己的那部分时不得把行标成 delivered，A 重试成功后才终结."""

        ok_calls: list[str] = []
        bad_calls: list[str] = []
        failing = {"now": True}

        def ok(event):
            ok_calls.append(event.event_id)

        def flaky(event):
            bad_calls.append(event.event_id)
            if failing["now"]:
                raise RuntimeError("flaky boom")

        first, second = handlers(EVENT, ok), handlers(EVENT, flaky)
        _emit("evt-dedup-owe", {"n": 5})
        unregister_event_handler(EVENT, first)
        unregister_event_handler(EVENT, second)
        late_calls: list[str] = []

        def third(event):
            late_calls.append(event.event_id)

        handlers(EVENT, third)

        merged = _dispatch()

        assert merged["claimed"] == 1 and merged["merged"] == 1 and merged["delivered"] == 0
        assert late_calls == ["evt-dedup-owe"]
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-owe")
        assert row.status == PENDING, "仍有订阅方欠重试，行必须保持 pending"
        assert row.delivered_handlers == [handler_identity(first), handler_identity(third)]
        assert row.failed_handlers == [handler_identity(second)]
        assert row.attempts == 0 and "flaky boom" in row.last_error

        unregister_event_handler(EVENT, third)
        handlers(EVENT, first)
        handlers(EVENT, second)
        failing["now"] = False
        final = _dispatch()

        assert final["claimed"] == 1 and final["delivered"] == 1
        assert len(ok_calls) == 1 and len(bad_calls) == 2
        row.refresh_from_db()
        assert row.status == DELIVERED and len(row.delivered_handlers) == 3
        assert row.failed_handlers == [] and row.last_error == ""


class TestDeliveredRowCompletionWindow:
    @pytest.mark.django_db
    def test_delivered_row_from_other_process_is_completed_for_local_subscriber(self, handlers):
        """另一进程发出并已投递的事件：本进程的订阅方不在已处理集合里，必须补投一次且只一次."""

        foreign = _foreign_delivered("evt-dedup-foreign")
        received: list[str] = []

        def local(event):
            received.append(event.event_id)

        handlers(EVENT, local)

        stats = _dispatch()

        assert stats["claimed"] == 1 and stats["merged"] == 1 and stats["delivered"] == 0
        assert received == ["evt-dedup-foreign"]
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-foreign")
        assert row.status == DELIVERED
        assert row.delivered_handlers == [OTHER_IDENTITY, handler_identity(local)]
        assert row.delivered_at == foreign.delivered_at, "补投不覆盖首次投递时间（保留期按首次投递计算）"
        assert _dispatch()["claimed"] == 0
        assert received == ["evt-dedup-foreign"]

    @pytest.mark.django_db
    def test_delivered_row_outside_completion_window_is_not_rescanned(self, handlers, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_DELIVERED_RESCAN_ENV, "60")
        _foreign_delivered("evt-dedup-stale", created_at=timezone.now() - timedelta(seconds=120))
        received: list[str] = []
        handlers(EVENT, lambda event: received.append(event.event_id))

        stats = _dispatch()

        assert stats["claimed"] == 0 and received == []
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-stale")
        assert row.delivered_handlers == [OTHER_IDENTITY]

    @pytest.mark.django_db
    def test_delivered_row_rescan_window_can_be_disabled(self, handlers, monkeypatch):
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_DELIVERED_RESCAN_ENV, "0")
        _foreign_delivered("evt-dedup-nowindow")
        received: list[str] = []
        handlers(EVENT, lambda event: received.append(event.event_id))

        assert _dispatch()["claimed"] == 0
        assert received == []

    @pytest.mark.django_db
    def test_failed_cross_process_completion_backs_off_and_keeps_done_set(self, handlers):
        _foreign_delivered("evt-dedup-foreign-fail")

        def always(_event):
            raise RuntimeError("foreign boom")

        local = handlers(EVENT, always)
        stats = _dispatch()

        assert stats["failed"] == 1 and stats["claimed"] == 1
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-foreign-fail")
        assert row.status == PENDING
        assert row.delivered_handlers == [OTHER_IDENTITY]
        assert row.failed_handlers == [handler_identity(local)]
        assert row.next_retry_at is not None and "foreign boom" in row.last_error


class TestClaimFencing:
    @pytest.mark.django_db
    def test_pending_claim_only_takes_rows_with_unhandled_local_subscribers(self, handlers):
        local = handlers(EVENT, lambda _event: None)
        identity = handler_identity(local)
        done_only = DomainEventOutbox.objects.create(
            event_id="evt-claim-done", name=EVENT, status=PENDING, delivered_handlers=[identity]
        )
        owed = DomainEventOutbox.objects.create(
            event_id="evt-claim-owed", name=EVENT, status=PENDING, delivered_handlers=["unit.claim.other"]
        )

        rows = fencing.claim_rows(
            DomainEventOutbox,
            {EVENT},
            10,
            timezone.now(),
            "worker-a",
            remaining={EVENT: set(event_handler_identities(EVENT))},
        )

        assert [row.event_id for row in rows] == ["evt-claim-owed"]
        owed.refresh_from_db()
        assert (owed.status, owed.attempts, owed.lease_owner) == (PROCESSING, 1, "worker-a")
        done_only.refresh_from_db()
        assert (done_only.status, done_only.attempts) == (PENDING, 0)

    @pytest.mark.django_db
    def test_release_restores_delivered_status_for_cross_process_claims(self):
        now = timezone.now()
        row = DomainEventOutbox.objects.create(
            event_id="evt-claim-release",
            name=EVENT,
            status=DELIVERED,
            delivered_handlers=[OTHER_IDENTITY],
            delivered_at=now,
        )
        claimed = fencing.claim_delivered_rows(DomainEventOutbox, [row.pk], now, "worker-b")
        assert len(claimed) == 1
        assert (claimed[0].status, claimed[0].attempts, claimed[0].lease_owner) == (PROCESSING, 1, "worker-b")

        stats = event_outbox._empty_stats()
        assert fencing.release_unhandled(DomainEventOutbox, claimed[0], now, stats) is True

        row.refresh_from_db()
        assert (row.status, row.attempts, row.lease_owner) == (DELIVERED, 0, "")
        assert row.delivered_handlers == [OTHER_IDENTITY]

    @pytest.mark.django_db
    def test_claim_delivered_rows_skips_rows_changed_since_scan(self):
        now = timezone.now()
        row = DomainEventOutbox.objects.create(
            event_id="evt-claim-skip",
            name=EVENT,
            status=DELIVERED,
            delivered_handlers=[OTHER_IDENTITY],
            delivered_at=now,
        )
        DomainEventOutbox.objects.filter(pk=row.pk).update(status=PENDING)

        assert fencing.claim_delivered_rows(DomainEventOutbox, [row.pk], now, "worker-c") == []
        row.refresh_from_db()
        assert (row.status, row.attempts) == (PENDING, 0)


def _subprocess_env(marker: Path) -> dict[str, str]:
    db = connection.settings_dict
    env = dict(os.environ)
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "tests.settings_pg",
            "DB_HOST": str(db["HOST"]),
            "DB_PORT": str(db["PORT"]),
            "DB_USER": str(db["USER"]),
            "DB_PASSWORD": str(db["PASSWORD"]),
            "DB_DATABASE": str(db["NAME"]),
            "XADMIN_EVENT_OUTBOX_ENABLED": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(PROJECT_ROOT),
            subscriber_module.MARKER_ENV: str(marker),
        }
    )
    return env


def _run_child(handler_name: str, event_name: str, marker: Path) -> dict:
    """真实子进程登记模块级订阅方并分派一轮（模拟 celery worker 等非 web 进程）."""

    script = (
        "import django, json\n"
        "django.setup()\n"
        "from common.core.events import register_event_handler\n"
        "from devtools.services import event_outbox\n"
        "from tests.unit.devtools import _outbox_subscriber_handlers as subscribers\n"
        f"register_event_handler({event_name!r}, subscribers.{handler_name})\n"
        "stats = event_outbox.dispatch_outbox(limit=20)\n"
        "print('STATS:' + json.dumps(stats, default=str))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(PROJECT_ROOT),
        env=_subprocess_env(marker),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    line = next(item for item in proc.stdout.splitlines() if item.startswith("STATS:"))
    return json.loads(line[len("STATS:") :])


@pytest.mark.django_db(transaction=True)
def test_real_subprocess_same_subscriber_is_not_repeated_across_processes(tmp_path):
    """多进程形态：父子进程登记同一个模块级处理器，身份一致 → 子进程领取后不得重复执行."""

    marker = tmp_path / "child.marker"
    identity = f"{subscriber_module.__name__}.on_stock_changed"
    register_event_handler(STOCK_EVENT, subscriber_module.on_stock_changed)
    try:
        assert _emit("evt-dedup-child-same", {"n": 7}, name=STOCK_EVENT) == 1
        row = DomainEventOutbox.objects.get(event_id="evt-dedup-child-same")
        assert row.status == DELIVERED
        assert row.delivered_handlers == [identity]
    finally:
        unregister_event_handler(STOCK_EVENT, subscriber_module.on_stock_changed)

    stats = _run_child("on_stock_changed", STOCK_EVENT, marker)

    assert stats["claimed"] == 0, stats
    assert not marker.exists(), "同一订阅方在另一个进程不得再次处理同一事件"
    row.refresh_from_db()
    assert row.status == DELIVERED and row.delivered_handlers == [identity]


@pytest.mark.django_db(transaction=True)
def test_real_subprocess_subscriber_missing_in_parent_is_delivered_once(tmp_path):
    """多进程形态：子进程独有的订阅方仍能处理父进程发出的事件，且只处理一次."""

    marker = tmp_path / "child-unique.marker"
    parent_calls: list[str] = []

    def parent_handler(event):
        parent_calls.append(event.event_id)

    register_event_handler(STOCK_EVENT, parent_handler)
    try:
        assert _emit("evt-dedup-child-unique", {"n": 8}, name=STOCK_EVENT) == 1
    finally:
        unregister_event_handler(STOCK_EVENT, parent_handler)

    stats = _run_child("on_stock_changed", STOCK_EVENT, marker)
    second = _run_child("on_stock_changed", STOCK_EVENT, marker)

    assert stats["claimed"] == 1 and stats["merged"] == 1, stats
    assert second["claimed"] == 0, second
    lines = marker.read_text(encoding="utf-8").splitlines()
    assert lines == ["stock:evt-dedup-child-unique:{'n': 8}"]
    assert parent_calls == ["evt-dedup-child-unique"]
    row = DomainEventOutbox.objects.get(event_id="evt-dedup-child-unique")
    assert row.status == DELIVERED
    assert row.delivered_handlers == [
        handler_identity(parent_handler),
        f"{subscriber_module.__name__}.on_stock_changed",
    ]
