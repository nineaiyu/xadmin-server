# -*- coding: utf-8 -*-
"""领域事件出箱运维面（PM-61）：``xadmin_outbox purge`` 子命令、自动分派顺带保留期清理、周期任务.

- (a) 已投递行按保留期清理：CLI ``purge --older-than-days N``，自动分派按独立节流间隔顺带清理；
- (b) 出箱自动分派不再只寄生在插件 watcher 线程：devtools 周期任务按间隔调用
  ``maybe_dispatch_outbox()``，使非 web 角色 / watcher 关闭时也能出箱（领取有租约围栏、幂等）。
"""

from __future__ import annotations

import io
import json
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from common.celery.decorator import get_register_period_tasks
from common.core.events import (
    emit_event,
    list_event_outboxes,
    register_event_outbox,
)
from devtools.models import DomainEventOutbox
from devtools.services import event_outbox
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_DELIVERED_RESCAN_ENV,
    EVENT_OUTBOX_PURGE_INTERVAL_ENV,
    EVENT_OUTBOX_RETENTION_DAYS_ENV,
)

EVENT = "test.outbox.retention"
DELIVERED = DomainEventOutbox.Status.DELIVERED
PENDING = DomainEventOutbox.Status.PENDING
DEAD = DomainEventOutbox.Status.DEAD


@pytest.fixture(autouse=True)
def _outbox_on(monkeypatch):
    monkeypatch.setenv(event_outbox.EVENT_OUTBOX_ENABLED_ENV, "1")
    if event_outbox.enqueue_domain_event not in list_event_outboxes():
        register_event_outbox(event_outbox.enqueue_domain_event)
    event_outbox.reset_auto_dispatch_state()
    yield
    event_outbox.reset_auto_dispatch_state()


def _emit(event_id: str) -> None:
    with TestCase.captureOnCommitCallbacks(execute=True):
        emit_event(EVENT, {"n": 1}, source="unit", event_id=event_id)


def _run_command(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin_outbox", *args, stdout=out, stderr=err)
    except Exception:  # noqa: BLE001 管理命令失败以退出码体现（CommandError 等统一转 code=1）
        code = 1
    return code, out.getvalue(), err.getvalue()


def _aged(event_id: str, *, status: str, days: int) -> DomainEventOutbox:
    """把一行回拨到 ``days`` 天前并置为指定状态（模拟历史遗留行）."""

    _emit(event_id)
    stamp = timezone.now() - timedelta(days=days)
    DomainEventOutbox.objects.filter(event_id=event_id).update(
        status=status, delivered_at=stamp if status == DELIVERED else None, updated_at=stamp
    )
    row = DomainEventOutbox.objects.get(event_id=event_id)
    DomainEventOutbox.objects.filter(pk=row.pk).update(created_at=stamp)
    return DomainEventOutbox.objects.get(event_id=event_id)


class TestPurgeCommand:
    @pytest.mark.django_db
    def test_purge_removes_only_expired_delivered_rows(self):
        _aged("evt-purge-old", status=DELIVERED, days=10)
        _aged("evt-purge-old-pending", status=PENDING, days=10)
        _aged("evt-purge-old-dead", status=DEAD, days=10)
        _aged("evt-purge-fresh", status=DELIVERED, days=1)

        code, out, _err = _run_command("purge", "--older-than-days", "7", "--json")

        assert code == 0
        assert json.loads(out) == {"ok": True, "action": "purge", "purged": 1, "older_than_days": 7}
        remaining = set(DomainEventOutbox.objects.values_list("event_id", flat=True))
        assert remaining == {"evt-purge-old-pending", "evt-purge-old-dead", "evt-purge-fresh"}

    @pytest.mark.django_db
    def test_purge_older_than_days_overrides_retention_env(self, monkeypatch):
        monkeypatch.setenv(EVENT_OUTBOX_RETENTION_DAYS_ENV, "30")
        _aged("evt-purge-cut", status=DELIVERED, days=10)

        code, out, _err = _run_command("purge", "--older-than-days", "5", "--json")

        assert code == 0
        assert json.loads(out)["purged"] == 1

    @pytest.mark.django_db
    def test_purge_defaults_to_retention_env(self, monkeypatch):
        monkeypatch.setenv(EVENT_OUTBOX_RETENTION_DAYS_ENV, "3")
        _aged("evt-purge-env", status=DELIVERED, days=5)
        _aged("evt-purge-env-keep", status=DELIVERED, days=2)

        code, out, _err = _run_command("purge", "--json")

        assert code == 0
        assert json.loads(out) == {"ok": True, "action": "purge", "purged": 1, "older_than_days": 3}

    @pytest.mark.django_db
    def test_purge_human_output(self):
        code, out, _err = _run_command("purge", "--older-than-days", "7")

        assert code == 0
        assert "purged=0" in out and "older_than_days=7" in out

    def test_purge_is_listed_among_actions_and_unknown_action_is_rejected(self):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="invalid choice") as excinfo:
            call_command("xadmin_outbox", "compact", stdout=io.StringIO(), stderr=io.StringIO())

        assert "purge" in str(excinfo.value)


class TestAutoPurge:
    @pytest.mark.django_db
    def test_maybe_dispatch_purges_expired_delivered_rows(self, monkeypatch):
        monkeypatch.setenv(EVENT_OUTBOX_RETENTION_DAYS_ENV, "1")
        monkeypatch.setenv(EVENT_OUTBOX_PURGE_INTERVAL_ENV, "0")
        _aged("evt-auto-old", status=DELIVERED, days=3)
        _aged("evt-auto-fresh", status=DELIVERED, days=0)

        stats = event_outbox.maybe_dispatch_outbox(limit=20)

        assert stats is not None and stats["purged"] == 1
        assert set(DomainEventOutbox.objects.values_list("event_id", flat=True)) == {"evt-auto-fresh"}

    @pytest.mark.django_db
    def test_auto_purge_is_throttled_independently_from_dispatch(self, monkeypatch):
        monkeypatch.setenv(EVENT_OUTBOX_PURGE_INTERVAL_ENV, "3600")
        monkeypatch.setenv(event_outbox.EVENT_OUTBOX_DISPATCH_INTERVAL_ENV, "0")  # 只观察清理节流
        _aged("evt-throttle-old", status=DELIVERED, days=30)
        purges = []
        real_purge = event_outbox.purge_delivered_outbox
        monkeypatch.setattr(
            event_outbox, "purge_delivered_outbox", lambda *a, **k: purges.append(1) or real_purge(*a, **k)
        )

        assert event_outbox.maybe_dispatch_outbox(limit=20) is not None
        _aged("evt-throttle-late", status=DELIVERED, days=30)
        assert event_outbox.maybe_dispatch_outbox(limit=20) is not None

        assert len(purges) == 1, "保留期清理按独立节流间隔执行，不随每轮分派重复删除"
        assert DomainEventOutbox.objects.filter(event_id="evt-throttle-late").exists()

    @pytest.mark.django_db
    def test_auto_purge_failure_does_not_break_dispatch(self, monkeypatch):
        def _boom(*_args, **_kwargs):
            raise RuntimeError("purge boom")

        monkeypatch.setattr(event_outbox, "purge_delivered_outbox", _boom)

        stats = event_outbox.maybe_dispatch_outbox(limit=20)

        assert stats is not None and stats["ok"] is True and "purged" not in stats

    def test_retention_rescan_and_purge_interval_env_parsing(self, monkeypatch):
        for name in (
            EVENT_OUTBOX_RETENTION_DAYS_ENV,
            EVENT_OUTBOX_DELIVERED_RESCAN_ENV,
            EVENT_OUTBOX_PURGE_INTERVAL_ENV,
        ):
            monkeypatch.delenv(name, raising=False)
        assert event_outbox.event_outbox_retention_days() == 7
        assert event_outbox.event_outbox_delivered_rescan_seconds() == 300.0
        assert event_outbox.event_outbox_purge_interval_seconds() == 3600.0
        monkeypatch.setenv(EVENT_OUTBOX_RETENTION_DAYS_ENV, "0")
        monkeypatch.setenv(EVENT_OUTBOX_DELIVERED_RESCAN_ENV, "0")
        monkeypatch.setenv(EVENT_OUTBOX_PURGE_INTERVAL_ENV, "0")
        assert event_outbox.event_outbox_retention_days() == 0
        assert event_outbox.event_outbox_delivered_rescan_seconds() == 0.0
        assert event_outbox.event_outbox_purge_interval_seconds() == 0.0
        for raw in ("-1", "abc"):
            monkeypatch.setenv(EVENT_OUTBOX_RETENTION_DAYS_ENV, raw)
            monkeypatch.setenv(EVENT_OUTBOX_DELIVERED_RESCAN_ENV, raw)
            monkeypatch.setenv(EVENT_OUTBOX_PURGE_INTERVAL_ENV, raw)
            assert event_outbox.event_outbox_retention_days() == 7
            assert event_outbox.event_outbox_delivered_rescan_seconds() == 300.0
            assert event_outbox.event_outbox_purge_interval_seconds() == 3600.0


class TestPeriodicDispatchTask:
    def test_dispatch_task_is_registered_as_periodic_task_and_dispatches(self, monkeypatch):
        """周期任务按间隔调用 ``maybe_dispatch_outbox()``：非 web 角色 / watcher 关闭时也能出箱."""

        import devtools.tasks as devtools_tasks

        entries = {detail["task"]: detail for entry in get_register_period_tasks() for detail in entry.values()}
        detail = entries["devtools.tasks.dispatch_event_outbox_job"]
        assert detail["interval"] == devtools_tasks.DISPATCH_INTERVAL_SECONDS
        assert detail["crontab"] is None and detail["args"] == () and detail["kwargs"] == {}

        calls: list[int] = []
        monkeypatch.setattr(
            event_outbox, "maybe_dispatch_outbox", lambda limit: calls.append(limit) or {"ok": True, "claimed": 0}
        )

        assert devtools_tasks.dispatch_event_outbox_job() == {"ok": True, "claimed": 0}
        assert calls == [devtools_tasks.DISPATCH_BATCH]

    def test_dispatch_task_swallows_dispatch_failures(self, monkeypatch):
        import devtools.tasks as devtools_tasks

        def _boom(limit):
            raise RuntimeError("dispatch boom")

        monkeypatch.setattr(event_outbox, "maybe_dispatch_outbox", _boom)

        assert devtools_tasks.dispatch_event_outbox_job() == {"ok": False, "error": "RuntimeError: dispatch boom"}
