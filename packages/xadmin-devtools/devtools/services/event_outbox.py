#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱服务：持久化入队、重试退避、死信队列与回放.

- :func:`enqueue_domain_event`：作为事件内核的出箱 sink 写入 ``DomainEventOutbox``
  （按 ``event_id`` 幂等；事务块内经 ``transaction.on_commit`` 延迟到提交后入箱，
  非事务场景立即写入；回滚不产生幽灵事件）。
- :func:`dispatch_outbox`：回收过期租约 → 仅领取本地有订阅方的事件 →
  事务内 ``select_for_update(skip_locked=True)`` 领取并投递，失败按指数退避重试，
  超过 ``max_attempts`` 进入死信（``dead``）。
- :func:`replay_dead_letter`：死信回放（重置为 ``pending``、清空错误与尝试次数）。
- :func:`maybe_dispatch_outbox`：供运行时 watcher 按节流间隔触发的自动分派入口。
- :func:`outbox_enqueue_failure_stats`：入箱失败计数与最近错误（结构化日志不含 payload）。

开关默认生产开启；pytest 下默认关闭（显式环境变量可覆盖），避免既有单测
无 DB 标记时产生数据库写入。
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from common.core.events import (
    DomainEvent,
    EventDispatchReport,
    dispatch_event,
    list_event_handlers,
)
from common.utils import get_logger

logger = get_logger(__name__)

#: 出箱总开关（合法真 / 假值优先于 pytest 与 settings 推断）
EVENT_OUTBOX_ENABLED_ENV = "XADMIN_EVENT_OUTBOX_ENABLED"
#: 单事件最大尝试次数（正整数，默认 5）
EVENT_OUTBOX_MAX_ATTEMPTS_ENV = "XADMIN_EVENT_OUTBOX_MAX_ATTEMPTS"
#: 退避基数秒数（正整数，默认 5）
EVENT_OUTBOX_RETRY_BASE_ENV = "XADMIN_EVENT_OUTBOX_RETRY_BASE_SECONDS"
#: processing 租约秒数（超过未完成即回收重试，默认 300）
EVENT_OUTBOX_LEASE_ENV = "XADMIN_EVENT_OUTBOX_LEASE_SECONDS"
#: watcher 自动分派节流间隔秒数（默认 1）
EVENT_OUTBOX_DISPATCH_INTERVAL_ENV = "XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS"

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_RETRY_BASE_SECONDS = 5
DEFAULT_LEASE_SECONDS = 300
DEFAULT_DISPATCH_INTERVAL_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 3600
MAX_ERROR_LENGTH = 4000

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

_ENQUEUE_FAILURE_LOCK = threading.Lock()
_ENQUEUE_FAILURE_STATS: dict[str, Any] = {"failures": 0, "last_error": "", "last_event_id": ""}
_AUTO_DISPATCH_LOCK = threading.Lock()
_LAST_AUTO_DISPATCH: float | None = None


def _parse_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return None


def _settings_enabled() -> bool | None:
    try:
        from django.conf import settings

        if not settings.configured or not hasattr(settings, "XADMIN_EVENT_OUTBOX_ENABLED"):
            return None
        return _parse_bool(settings.XADMIN_EVENT_OUTBOX_ENABLED)
    except Exception:  # noqa: BLE001 Django 未配置按未设置处理
        return None


def event_outbox_enabled() -> bool:
    """是否启用领域事件出箱（环境变量 > pytest 关闭 > settings 同名项 > 默认开启）。"""

    raw = _parse_bool(os.environ.get(EVENT_OUTBOX_ENABLED_ENV))
    if raw is not None:
        return raw
    if os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        return False
    configured = _settings_enabled()
    if configured is not None:
        return configured
    return True


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def event_outbox_max_attempts() -> int:
    """单事件最大投递尝试次数（非法 / 非正值回落默认 5）。"""

    return _env_positive_int(EVENT_OUTBOX_MAX_ATTEMPTS_ENV, DEFAULT_MAX_ATTEMPTS)


def event_outbox_retry_base_seconds() -> int:
    """重试退避基数秒数（非法 / 非正值回落默认 5）。"""

    return _env_positive_int(EVENT_OUTBOX_RETRY_BASE_ENV, DEFAULT_RETRY_BASE_SECONDS)


def event_outbox_lease_seconds() -> int:
    """processing 租约秒数（非法 / 非正值回落默认 300）。"""

    return _env_positive_int(EVENT_OUTBOX_LEASE_ENV, DEFAULT_LEASE_SECONDS)


def event_outbox_dispatch_interval_seconds() -> float:
    """自动分派节流间隔秒数（非负；非法回落默认 1 秒）。"""

    raw = os.environ.get(EVENT_OUTBOX_DISPATCH_INTERVAL_ENV, "").strip()
    if not raw:
        return DEFAULT_DISPATCH_INTERVAL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_DISPATCH_INTERVAL_SECONDS
    return value if value >= 0 else DEFAULT_DISPATCH_INTERVAL_SECONDS


def _get_outbox_model() -> Any:
    try:
        from django.apps import apps

        if not apps.ready:
            return None
        return apps.get_model("devtools", "DomainEventOutbox")
    except Exception:  # noqa: BLE001 Django 未就绪 / 未配置时视为不可用
        return None


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        try:
            from django.utils import timezone

            return cast(datetime, timezone.now())
        except Exception:  # noqa: BLE001 Django 未配置时回退系统 UTC
            return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now


def _normalize_payload(payload: Any) -> Any:
    try:
        return json.loads(json.dumps(payload, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001 不可序列化 / 循环引用 payload 降级为摘要
        try:
            return {"__repr__": repr(payload)[:MAX_ERROR_LENGTH]}
        except Exception:  # noqa: BLE001 repr 自身失败时丢弃 payload
            return None


def outbox_enqueue_failure_stats() -> dict[str, Any]:
    """返回入箱失败统计快照（失败次数 / 最近错误 / 最近事件 ID，不含 payload）。"""

    with _ENQUEUE_FAILURE_LOCK:
        return dict(_ENQUEUE_FAILURE_STATS)


def _warn_enqueue_failure(event: DomainEvent, exc: Exception) -> None:
    event_id = str(getattr(event, "event_id", "") or "")[:64]
    name = str(getattr(event, "name", "") or "")[:128]
    source = str(getattr(event, "source", "") or "")[:128]
    error_text = _summarize_error(exc)
    with _ENQUEUE_FAILURE_LOCK:
        _ENQUEUE_FAILURE_STATS["failures"] = int(_ENQUEUE_FAILURE_STATS["failures"]) + 1
        _ENQUEUE_FAILURE_STATS["last_error"] = error_text
        _ENQUEUE_FAILURE_STATS["last_event_id"] = event_id
    logger.warning("领域事件出箱入队失败：event_id=%s name=%s source=%s error=%s", event_id, name, source, error_text)


def _enqueue_now(event: DomainEvent) -> bool:
    """立即把领域事件写入出箱表（幂等；关闭 / DB 不可用 / 异常均返回 ``False`` 不抛出）。"""
    model = _get_outbox_model() if event_outbox_enabled() else None
    if model is None:
        return False
    event_id = str(getattr(event, "event_id", "") or "").strip() or uuid4().hex
    now = _resolve_now(None)
    defaults: dict[str, Any] = {
        "name": str(getattr(event, "name", "") or "")[:128],
        "version": str(getattr(event, "version", "") or "1")[:32],
        "source": str(getattr(event, "source", "") or "")[:128],
        "payload": _normalize_payload(getattr(event, "payload", None)),
        "status": model.Status.PENDING,
        "attempts": 0,
        "max_attempts": event_outbox_max_attempts(),
        "next_retry_at": now,
        "last_error": "",
    }
    try:
        _row, created = model.objects.get_or_create(event_id=event_id[:64], defaults=defaults)
    except Exception as exc:  # noqa: BLE001 出箱旁路失败不得阻断业务主流程
        _warn_enqueue_failure(event, exc)
        return False
    return bool(created)


def enqueue_domain_event(event: DomainEvent) -> bool:
    """把领域事件写入出箱表；幂等（重复 ``event_id`` 返回 ``False``）。

    事务块内经 ``transaction.on_commit`` 延迟入箱并返回 ``True``（已排队）；非事务立即写入；
    关闭、DB 未就绪 / 未迁移或写入异常时返回 ``False``，绝不抛出。
    """
    if not event_outbox_enabled() or _get_outbox_model() is None:
        return False
    try:
        from django.apps import apps
        from django.db import connection, transaction

        if apps.ready and connection.in_atomic_block:
            transaction.on_commit(lambda: _enqueue_now(event))
            return True
    except Exception:  # noqa: BLE001 Django 未配置时按非事务立即入箱
        pass
    return _enqueue_now(event)


def _empty_stats() -> dict[str, Any]:
    return {
        "ok": True,
        "disabled": False,
        "claimed": 0,
        "delivered": 0,
        "failed": 0,
        "dead": 0,
        "pending_released": 0,
        "skipped_no_handlers": 0,
        "lease_reclaimed": 0,
        "errors": [],
    }


def _summarize_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]


def _retry_delay_seconds(attempts: int) -> int:
    base = event_outbox_retry_base_seconds()
    exponent = min(max(int(attempts) - 1, 0), 20)
    return int(min(base * (2**exponent), MAX_BACKOFF_SECONDS))


def _reclaim_expired_leases(model: Any, now: datetime, stats: dict[str, Any]) -> None:
    cutoff = now - timedelta(seconds=event_outbox_lease_seconds())
    stale_ids = list(
        model.objects.filter(status=model.Status.PROCESSING, updated_at__lt=cutoff).values_list("id", flat=True)[:1000]
    )
    if not stale_ids:
        return
    released = model.objects.filter(pk__in=stale_ids, status=model.Status.PROCESSING).update(
        status=model.Status.PENDING,
        next_retry_at=now,
        updated_at=now,
    )
    stats["lease_reclaimed"] += int(released)


def _claim_rows(model: Any, handler_names: set[str], limit: int, now: datetime) -> list[Any]:
    from django.db import transaction
    from django.db.models import F, Q

    with transaction.atomic():
        pks = list(
            model.objects.select_for_update(skip_locked=True)
            .filter(status=model.Status.PENDING, name__in=handler_names)
            .filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
            .order_by("created_at", "id")
            .values_list("id", flat=True)[: max(int(limit), 0)]
        )
        if not pks:
            return []
        model.objects.filter(pk__in=pks, status=model.Status.PENDING).update(
            status=model.Status.PROCESSING,
            attempts=F("attempts") + 1,
            updated_at=now,
        )
    return list(model.objects.filter(pk__in=pks).order_by("created_at", "id"))


def _release_unhandled_row(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> None:
    model.objects.filter(pk=row.pk).update(
        status=model.Status.PENDING,
        attempts=max(int(row.attempts or 0) - 1, 0),
        next_retry_at=None,
        updated_at=now,
    )
    stats["pending_released"] += 1
    stats["skipped_no_handlers"] += 1


def _record_failure(model: Any, row: Any, report: EventDispatchReport, now: datetime, stats: dict[str, Any]) -> None:
    error_text = "; ".join(report.errors) if report.errors else "dispatch failed"
    error_text = error_text[:MAX_ERROR_LENGTH]
    stats["failed"] += 1
    if report.errors:
        stats["errors"].append(f"{row.event_id}: {error_text}")
    if int(row.attempts or 0) >= int(row.max_attempts or 0):
        model.objects.filter(pk=row.pk).update(
            status=model.Status.DEAD,
            last_error=error_text,
            next_retry_at=None,
            updated_at=now,
        )
        stats["dead"] += 1
        return
    next_retry_at = now + timedelta(seconds=_retry_delay_seconds(int(row.attempts or 1)))
    model.objects.filter(pk=row.pk).update(
        status=model.Status.PENDING,
        last_error=error_text,
        next_retry_at=next_retry_at,
        updated_at=now,
    )


def _process_row(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> None:
    event = DomainEvent(
        name=row.name,
        payload=row.payload,
        version=row.version,
        source=row.source,
        event_id=row.event_id,
        occurred_at=row.created_at.isoformat() if row.created_at else "",
    )
    try:
        report = dispatch_event(event)
    except Exception as exc:  # noqa: BLE001 构造事件非法等异常按投递失败进入重试 / 死信
        report = EventDispatchReport(failed=1, errors=(_summarize_error(exc),))
    if report.failed == 0 and report.delivered > 0:
        model.objects.filter(pk=row.pk).update(
            status=model.Status.DELIVERED,
            delivered_at=now,
            last_error="",
            next_retry_at=None,
            updated_at=now,
        )
        stats["delivered"] += 1
        return
    if report.failed == 0:
        _release_unhandled_row(model, row, now, stats)
        return
    _record_failure(model, row, report, now, stats)


def dispatch_outbox(limit: int = 100, *, now: datetime | None = None) -> dict[str, Any]:
    """投递出箱事件：领取 → 本地分发 → 标记成功 / 退避重试 / 死信。

    仅领取本地已注册订阅方的事件名对应行；无 handler 的行保持 pending，
    由具备订阅的进程处理。竞争消费由 ``select_for_update(skip_locked=True)`` 保证。
    """

    stats = _empty_stats()
    if not event_outbox_enabled():
        stats["ok"] = False
        stats["disabled"] = True
        return stats
    model = _get_outbox_model()
    if model is None:
        stats["ok"] = False
        stats["errors"].append("事件出箱模型不可用")
        return stats
    handler_names = {registration.name for registration in list_event_handlers()}
    if not handler_names:
        return stats
    resolved_now = _resolve_now(now)
    try:
        _reclaim_expired_leases(model, resolved_now, stats)
        rows = _claim_rows(model, handler_names, limit, resolved_now)
    except Exception as exc:  # noqa: BLE001 领取阶段 DB 异常不抛出，返回统计
        stats["ok"] = False
        stats["errors"].append(_summarize_error(exc))
        logger.debug("领域事件出箱领取失败：%s", exc)
        return stats
    stats["claimed"] = len(rows)
    for row in rows:
        try:
            _process_row(model, row, resolved_now, stats)
        except Exception as exc:  # noqa: BLE001 单条结果写回失败不阻断其余事件
            stats["failed"] += 1
            stats["errors"].append(_summarize_error(exc))
            logger.warning("领域事件出箱结果写回失败：event_id=%s error=%s", row.event_id, exc)
    return stats


def _serialize_row(row: Any) -> dict[str, Any]:
    return {
        "event_id": row.event_id,
        "name": row.name,
        "version": row.version,
        "source": row.source,
        "payload": row.payload,
        "status": row.status,
        "attempts": row.attempts,
        "max_attempts": row.max_attempts,
        "next_retry_at": row.next_retry_at.isoformat() if row.next_retry_at else None,
        "last_error": row.last_error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "delivered_at": row.delivered_at.isoformat() if row.delivered_at else None,
    }


def list_outbox(status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """列出出箱记录（按创建顺序，可选状态过滤；返回 JSON 友好字典列表）。"""

    model = _get_outbox_model()
    if model is None:
        return []
    queryset = model.objects.all()
    if status:
        queryset = queryset.filter(status=status)
    rows = queryset.order_by("created_at", "id")[: max(int(limit), 0)]
    return [_serialize_row(row) for row in rows]


def list_dead_letters(limit: int = 100) -> list[dict[str, Any]]:
    """列出死信队列（``status="dead"``）。"""

    return list_outbox(status="dead", limit=limit)


def replay_dead_letter(event_id: str, *, reset_attempts: bool = True) -> bool:
    """回放死信：仅 ``dead`` 行改回 ``pending``，清空 ``last_error`` 并立即允许重试。

    ``reset_attempts=True`` 时尝试次数归零（默认）；返回是否更新了记录。
    """

    model = _get_outbox_model()
    text = str(event_id or "").strip()
    if model is None or not text:
        return False
    now = _resolve_now(None)
    updates: dict[str, Any] = {
        "status": model.Status.PENDING,
        "next_retry_at": now,
        "last_error": "",
        "updated_at": now,
    }
    if reset_attempts:
        updates["attempts"] = 0
    updated = model.objects.filter(event_id=text, status=model.Status.DEAD).update(**updates)
    return int(updated) > 0


def purge_delivered_outbox(older_than_days: int = 7) -> int:
    """清理已投递且超过保留天数的出箱记录，返回删除条数。"""

    model = _get_outbox_model()
    if model is None:
        return 0
    from django.db.models import Q

    cutoff = _resolve_now(None) - timedelta(days=max(int(older_than_days), 0))
    deleted, _ = (
        model.objects.filter(status=model.Status.DELIVERED)
        .filter(Q(delivered_at__lt=cutoff) | Q(delivered_at__isnull=True, updated_at__lt=cutoff))
        .delete()
    )
    return int(deleted or 0)


def maybe_dispatch_outbox(limit: int = 20) -> dict[str, Any] | None:
    """按节流间隔触发自动分派（关闭或未到间隔返回 ``None``）。"""

    if not event_outbox_enabled():
        return None
    interval = event_outbox_dispatch_interval_seconds()
    current = time.monotonic()
    with _AUTO_DISPATCH_LOCK:
        global _LAST_AUTO_DISPATCH
        if _LAST_AUTO_DISPATCH is not None and current - _LAST_AUTO_DISPATCH < interval:
            return None
        _LAST_AUTO_DISPATCH = current
    return dispatch_outbox(limit=limit)
