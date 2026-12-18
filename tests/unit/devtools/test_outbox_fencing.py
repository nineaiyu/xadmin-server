# -*- coding: utf-8 -*-
"""领域事件出箱 fencing（owner / epoch + CAS）与过期 worker 竞态测试.

使用真实 PostgreSQL 与两个并发处理者：A 领取后 handler 阻塞并超过租约，
B 回收、重新领取并成功投递；随后放行 A，验证 A 的晚到完成 / 失败 / 死信 /
释放写回全部因 CAS 条件不成立被忽略，行状态与 attempts / epoch 不回退。
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.db import close_old_connections, connection
from django.test import TestCase
from django.utils import timezone

from common.core.events import (
    DomainEvent,
    list_event_outboxes,
    register_event_handler,
    register_event_outbox,
    unregister_event_handler,
)
from devtools.models import DomainEventOutbox
from devtools.services import event_outbox
from devtools.services import event_outbox_fencing as fencing


@pytest.fixture(autouse=True)
def _outbox_on(monkeypatch):
    monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "1")
    if event_outbox.enqueue_domain_event not in list_event_outboxes():
        register_event_outbox(event_outbox.enqueue_domain_event)
    yield


def _event_id() -> str:
    return f"evt-fence-{uuid4().hex}"


def _enqueue(name: str, event_id: str, payload=None) -> None:
    with TestCase.captureOnCommitCallbacks(execute=True):
        created = event_outbox.enqueue_domain_event(
            DomainEvent(
                name=name,
                payload=payload or {"n": 1},
                version="1",
                source="unit",
                event_id=event_id,
                occurred_at=datetime.now(UTC).isoformat(),
            )
        )
    assert created is True


@pytest.mark.django_db(transaction=True)
def test_concurrent_expired_worker_cannot_overwrite_delivered():
    event_name = "test.outbox.fence.race"
    event_id = _event_id()
    first_started = threading.Event()
    release_first = threading.Event()
    calls: list[str] = []
    errors: list[BaseException] = []

    def handler(event: DomainEvent) -> None:
        calls.append(event.event_id)
        if len(calls) == 1:
            first_started.set()
            if not release_first.wait(15):
                raise RuntimeError("test did not release first handler")

    register_event_handler(event_name, handler)
    _enqueue(event_name, event_id, {"n": 41})
    t0 = timezone.now() + timedelta(seconds=1)
    a_stats: dict[str, object] = {}

    def run_a() -> None:
        close_old_connections()
        try:
            a_stats.update(event_outbox.dispatch_outbox(limit=10, now=t0, owner="worker-a"))
        except BaseException as exc:  # noqa: BLE001 记录后由主线程断言
            errors.append(exc)
        finally:
            connection.close()

    worker = threading.Thread(target=run_a, name="outbox-worker-a")
    try:
        worker.start()
        assert first_started.wait(10), f"worker A 未进入 handler；stats={a_stats} errors={errors}"
        row = DomainEventOutbox.objects.get(event_id=event_id)
        assert row.status == DomainEventOutbox.Status.PROCESSING
        assert (row.attempts, row.epoch, row.lease_owner) == (1, 1, "worker-a")
        assert row.updated_at == t0

        lease_seconds = event_outbox.event_outbox_lease_seconds()
        t1 = t0 + timedelta(seconds=lease_seconds + 1)
        b_stats = event_outbox.dispatch_outbox(limit=10, now=t1, owner="worker-b")
        assert b_stats["lease_reclaimed"] == 1
        assert b_stats["claimed"] == 1 and b_stats["delivered"] == 1
        assert b_stats["cas_conflicts"] == 0

        delivered = DomainEventOutbox.objects.get(event_id=event_id)
        assert delivered.status == DomainEventOutbox.Status.DELIVERED
        assert (delivered.attempts, delivered.epoch, delivered.lease_owner) == (2, 3, "")
        assert delivered.delivered_at == t1
        assert delivered.next_retry_at is None
        assert len(calls) == 2

        release_first.set()
        worker.join(15)
        assert not worker.is_alive(), "worker A 未在 handler 放行后及时结束"
        assert not errors, errors
        assert a_stats["claimed"] == 1
        assert a_stats["delivered"] == 0 and a_stats["failed"] == 0
        assert a_stats["cas_conflicts"] == 1
        assert a_stats["conflicts"] == [event_id]
    finally:
        release_first.set()
        if worker.is_alive():
            worker.join(15)
        unregister_event_handler(event_name, handler)

    final = DomainEventOutbox.objects.get(event_id=event_id)
    assert final.status == DomainEventOutbox.Status.DELIVERED
    assert (final.attempts, final.epoch, final.lease_owner) == (2, 3, "")
    assert final.delivered_at == t1
    assert final.last_error == "" and final.next_retry_at is None
    assert len(calls) == 2
    assert event_id not in [item["event_id"] for item in event_outbox.list_dead_letters()]


@pytest.mark.django_db
def test_stale_worker_failure_dlq_and_release_cannot_overwrite_delivered():
    model = DomainEventOutbox
    event_name = "test.outbox.fence.stale"
    event_id = _event_id()
    _enqueue(event_name, event_id, {"n": 42})
    t0 = timezone.now()
    old_rows = fencing.claim_rows(model, {event_name}, 10, t0, "worker-a")
    assert len(old_rows) == 1
    old_row = old_rows[0]
    assert (old_row.attempts, old_row.epoch, old_row.lease_owner) == (1, 1, "worker-a")

    lease_seconds = event_outbox.event_outbox_lease_seconds()
    t1 = t0 + timedelta(seconds=lease_seconds + 1)
    reclaim_stats = event_outbox._empty_stats()
    fencing.reclaim_expired_leases(model, t1, reclaim_stats, lease_seconds=lease_seconds)
    assert reclaim_stats["lease_reclaimed"] == 1
    reclaimed = model.objects.get(event_id=event_id)
    assert reclaimed.status == model.Status.PENDING
    assert (reclaimed.attempts, reclaimed.epoch, reclaimed.lease_owner) == (1, 2, "")

    # B 尚未领取时，A 的过期失败写回也不得把行改为 pending/dead。
    mid_stats = event_outbox._empty_stats()
    assert (
        fencing.finish_failure(model, old_row, t1, mid_stats, error_text="late dead", dead=True, next_retry_at=None)
        is False
    )
    assert (
        fencing.finish_failure(model, old_row, t1, mid_stats, error_text="late retry", dead=False, next_retry_at=t1)
        is False
    )
    assert model.objects.get(event_id=event_id).status == model.Status.PENDING
    assert mid_stats["cas_conflicts"] == 2

    new_rows = fencing.claim_rows(model, {event_name}, 10, t1, "worker-b")
    assert len(new_rows) == 1
    new_row = new_rows[0]
    assert (new_row.attempts, new_row.epoch, new_row.lease_owner) == (2, 3, "worker-b")
    delivered_stats = event_outbox._empty_stats()
    assert fencing.mark_delivered(model, new_row, t1, delivered_stats) is True
    assert delivered_stats["cas_conflicts"] == 0

    late_stats = event_outbox._empty_stats()
    assert (
        fencing.finish_failure(model, old_row, t1, late_stats, error_text="late dead", dead=True, next_retry_at=None)
        is False
    )
    assert (
        fencing.finish_failure(model, old_row, t1, late_stats, error_text="late retry", dead=False, next_retry_at=t1)
        is False
    )
    assert fencing.mark_delivered(model, old_row, t1, late_stats) is False
    assert fencing.release_unhandled(model, old_row, t1, late_stats) is False
    assert late_stats["cas_conflicts"] == 4
    assert late_stats["conflicts"] == [event_id] * 4

    row = model.objects.get(event_id=event_id)
    assert row.status == model.Status.DELIVERED
    assert (row.attempts, row.epoch, row.lease_owner) == (2, 3, "")
    assert row.delivered_at == t1 and row.next_retry_at is None
    assert row.last_error == ""
    assert event_id not in [item["event_id"] for item in event_outbox.list_dead_letters()]


@pytest.mark.django_db
def test_old_worker_cannot_revive_dead_letter():
    model = DomainEventOutbox
    event_name = "test.outbox.fence.dead"
    event_id = _event_id()
    _enqueue(event_name, event_id, {"n": 43})
    t0 = timezone.now()
    old_row = fencing.claim_rows(model, {event_name}, 10, t0, "worker-a")[0]
    t1 = t0 + timedelta(seconds=event_outbox.event_outbox_lease_seconds() + 1)
    reclaim_stats = event_outbox._empty_stats()
    fencing.reclaim_expired_leases(model, t1, reclaim_stats, lease_seconds=event_outbox.event_outbox_lease_seconds())
    new_row = fencing.claim_rows(model, {event_name}, 10, t1, "worker-b")[0]
    assert (new_row.attempts, new_row.epoch, new_row.lease_owner) == (2, 3, "worker-b")

    dead_stats = event_outbox._empty_stats()
    assert (
        fencing.finish_failure(model, new_row, t1, dead_stats, error_text="always boom", dead=True, next_retry_at=None)
        is True
    )
    dead = model.objects.get(event_id=event_id)
    assert dead.status == model.Status.DEAD
    assert (dead.attempts, dead.epoch, dead.lease_owner) == (2, 3, "")
    assert dead.last_error == "always boom" and dead.next_retry_at is None

    late_stats = event_outbox._empty_stats()
    assert fencing.mark_delivered(model, old_row, t1, late_stats) is False
    assert (
        fencing.finish_failure(model, old_row, t1, late_stats, error_text="late retry", dead=False, next_retry_at=t1)
        is False
    )
    assert fencing.release_unhandled(model, old_row, t1, late_stats) is False
    assert late_stats["cas_conflicts"] == 3

    still_dead = model.objects.get(event_id=event_id)
    assert still_dead.status == model.Status.DEAD
    assert (still_dead.attempts, still_dead.epoch, still_dead.lease_owner) == (2, 3, "")
    assert still_dead.last_error == "always boom" and still_dead.next_retry_at is None

    # 新 worker 也不能领取死信；旧 worker 的晚到写回无法将其复活。
    received: list[str] = []

    def collect(event: DomainEvent) -> None:
        received.append(event.event_id)

    register_event_handler(event_name, collect)
    try:
        next_stats = event_outbox.dispatch_outbox(limit=10, now=t1 + timedelta(seconds=600), owner="worker-c")
    finally:
        unregister_event_handler(event_name, collect)
    assert next_stats["claimed"] == 0 and next_stats["delivered"] == 0
    assert received == []
    final = model.objects.get(event_id=event_id)
    assert final.status == model.Status.DEAD and final.attempts == 2 and final.last_error == "always boom"
    assert event_id in [item["event_id"] for item in event_outbox.list_dead_letters()]


@pytest.mark.django_db
def test_release_processing_leases_only_releases_matching_owner():
    model = DomainEventOutbox
    name = "test.outbox.fence.owner"
    id_a, id_b = _event_id(), _event_id()
    _enqueue(name, id_a, {"n": 44})
    _enqueue(name, id_b, {"n": 45})
    t0 = timezone.now()
    row_a = fencing.claim_rows(model, {name}, 1, t0, "owner-a")[0]
    row_b = fencing.claim_rows(model, {name}, 1, t0, "owner-b")[0]
    assert row_a.event_id == id_a and row_b.event_id == id_b

    t1 = t0 + timedelta(seconds=5)
    released = event_outbox.release_processing_leases("owner-a", now=t1)
    assert released == 1
    fresh_a = model.objects.get(event_id=id_a)
    assert fresh_a.status == model.Status.PENDING
    assert (fresh_a.attempts, fresh_a.epoch, fresh_a.lease_owner) == (1, 2, "")
    assert fresh_a.next_retry_at == t1
    fresh_b = model.objects.get(event_id=id_b)
    assert fresh_b.status == model.Status.PROCESSING
    assert (fresh_b.attempts, fresh_b.epoch, fresh_b.lease_owner) == (1, 1, "owner-b")

    assert event_outbox.release_processing_leases("owner-b", now=t1) == 1
    fresh_b = model.objects.get(event_id=id_b)
    assert fresh_b.status == model.Status.PENDING
    assert (fresh_b.attempts, fresh_b.epoch, fresh_b.lease_owner) == (1, 2, "")
    assert event_outbox.release_processing_leases("", now=t1) == 0
    # 仅 owner 过滤：即便处理者名不同也已是 pending，重复调用不增加 epoch。
    assert event_outbox.release_processing_leases("owner-b", now=t1) == 0
    assert model.objects.get(event_id=id_b).epoch == 2
