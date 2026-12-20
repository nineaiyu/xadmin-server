#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱服务：持久化入队、按订阅方去重、重试退避、死信队列、回放与保留期清理.

- :func:`enqueue_domain_event`：作为事件内核的出箱 sink 写入 ``DomainEventOutbox``
  （按 ``event_id`` 幂等；事务块内经 ``transaction.on_commit`` 延迟到提交后入箱，
  非事务场景立即写入；回滚不产生幽灵事件）。``emit_event`` 先本地同步分发再把事件与
  分发报告交给本 sink：已成功处理的订阅方身份写入 ``delivered_handlers``、失败的写入
  ``failed_handlers``；本地全部成功（至少一个订阅方）直接 ``delivered``，否则保持 ``pending``。
- :func:`dispatch_outbox`：回收过期租约 → 领取「本进程仍有订阅方未处理」的行（待投递行，
  以及最近 ``XADMIN_EVENT_OUTBOX_DELIVERED_RESCAN_SECONDS`` 内创建的已投递行）→ 跳过已
  处理的订阅方后分发 → 合并进度；没有待重试订阅方时 ``delivered``，仍有其它进程的订阅方
  欠重试时只合并不终结，失败按指数退避重试、超过 ``max_attempts`` 进入死信（``dead``）。
  **同一事件对每个订阅方恰好处理一次，失败则是至少一次**；处理方仍应保持幂等
  （进程在本地分发与入箱之间崩溃会丢跨进程副本，租约过期后可能重投）。
- :func:`replay_dead_letter`：死信回放（重置为 ``pending``、清空错误与尝试次数，保留已处理集合）。
- :func:`purge_delivered_outbox`：清理超过保留期的已投递行（CLI ``purge`` 与自动分派顺带调用）。
- :func:`maybe_dispatch_outbox`：watcher / 周期任务按节流间隔触发的自动分派入口。
- :func:`outbox_enqueue_failure_stats`：入箱失败计数与最近错误（结构化日志不含 payload）。

开关默认生产开启；pytest 下默认关闭（显式环境变量可覆盖），避免既有单测
无 DB 标记时产生数据库写入。运行参数见 :mod:`devtools.services.event_outbox_config`。
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from common.core.events import (
    DomainEvent,
    EventDispatchReport,
    dispatch_event,
    event_handler_identities,
    list_event_handlers,
)
from common.utils import get_logger
from devtools.services import event_outbox_fencing as fencing
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_DELIVERED_RESCAN_ENV as EVENT_OUTBOX_DELIVERED_RESCAN_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_DISPATCH_INTERVAL_ENV as EVENT_OUTBOX_DISPATCH_INTERVAL_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_ENABLED_ENV as EVENT_OUTBOX_ENABLED_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_LEASE_ENV as EVENT_OUTBOX_LEASE_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_MAX_ATTEMPTS_ENV as EVENT_OUTBOX_MAX_ATTEMPTS_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_PURGE_INTERVAL_ENV as EVENT_OUTBOX_PURGE_INTERVAL_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_RETENTION_DAYS_ENV as EVENT_OUTBOX_RETENTION_DAYS_ENV,
)
from devtools.services.event_outbox_config import (
    EVENT_OUTBOX_RETRY_BASE_ENV as EVENT_OUTBOX_RETRY_BASE_ENV,
)
from devtools.services.event_outbox_config import (
    event_outbox_delivered_rescan_seconds as event_outbox_delivered_rescan_seconds,
)
from devtools.services.event_outbox_config import (
    event_outbox_dispatch_interval_seconds as event_outbox_dispatch_interval_seconds,
)
from devtools.services.event_outbox_config import (
    event_outbox_enabled as event_outbox_enabled,
)
from devtools.services.event_outbox_config import (
    event_outbox_lease_seconds as event_outbox_lease_seconds,
)
from devtools.services.event_outbox_config import (
    event_outbox_max_attempts as event_outbox_max_attempts,
)
from devtools.services.event_outbox_config import (
    event_outbox_purge_interval_seconds as event_outbox_purge_interval_seconds,
)
from devtools.services.event_outbox_config import (
    event_outbox_retention_days as event_outbox_retention_days,
)
from devtools.services.event_outbox_config import (
    event_outbox_retry_base_seconds as event_outbox_retry_base_seconds,
)
from devtools.services.event_outbox_ops import list_dead_letters as list_dead_letters
from devtools.services.event_outbox_ops import list_outbox as list_outbox
from devtools.services.event_outbox_ops import purge_delivered_outbox as purge_delivered_outbox
from devtools.services.event_outbox_ops import replay_dead_letter as replay_dead_letter

logger = get_logger(__name__)

MAX_BACKOFF_SECONDS = 3600
MAX_ERROR_LENGTH = 4000
_ENQUEUE_FAILURE_LOCK = threading.Lock()
_ENQUEUE_FAILURE_STATS: dict[str, Any] = {"failures": 0, "last_error": "", "last_event_id": ""}
_AUTO_DISPATCH_LOCK = threading.Lock()
#: 自动分派 / 自动清理最近一次执行时刻（``time.monotonic``；缺省表示本进程尚未执行）
_LAST_RUN: dict[str, float] = {}


def _get_outbox_model() -> Any:
    try:
        from django.apps import apps

        # AppConfig.ready() 期间模型已就绪（models_ready），apps.ready 要等全部 ready 结束；
        # 启动期插件生命周期事件需经出箱 sink 入箱。
        if not apps.models_ready:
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


def _identities(value: Any) -> list[str]:
    """行上的订阅方身份数组（去重保序；空值 / 旧数据按空列表处理）。"""

    return list(dict.fromkeys(str(item) for item in (value or []) if item))


def _merge_identities(existing: list[str], added: Collection[str]) -> list[str]:
    return list(dict.fromkeys([*existing, *added]))


def _local_progress(name: str, report: EventDispatchReport | None) -> tuple[list[str], list[str], str]:
    """按本地分发报告得出 ``(已处理身份, 待重试身份, 错误摘要)``；无报告（直接入箱）视为零订阅方."""

    if report is None:
        return [], [], ""
    handled = [str(item) for item in report.delivered_handlers if item]
    owed = [item for item in event_handler_identities(name) if item not in handled] if report.failed else []
    return handled, owed, "; ".join(report.errors)[:MAX_ERROR_LENGTH]


def _enqueue_now(event: DomainEvent, progress: tuple[list[str], list[str], str] | None = None) -> bool:
    """立即把领域事件写入出箱表（幂等；关闭 / DB 不可用 / 异常均返回 ``False`` 不抛出）.

    ``progress`` 为发布方本地分发进度：没有待重试订阅方且至少处理了一个订阅方时直接
    ``delivered``；否则 ``pending``，由任何「仍有订阅方未处理」的进程领取。
    """

    model = _get_outbox_model() if event_outbox_enabled() else None
    if model is None:
        return False
    event_id = str(getattr(event, "event_id", "") or "").strip() or uuid4().hex
    now = _resolve_now(None)
    handled, owed, error_text = progress if progress is not None else _local_progress(event.name, None)
    complete = progress is not None and not owed and bool(handled)
    defaults: dict[str, Any] = {
        "name": str(getattr(event, "name", "") or "")[:128],
        "version": str(getattr(event, "version", "") or "1")[:32],
        "source": str(getattr(event, "source", "") or "")[:128],
        "payload": _normalize_payload(getattr(event, "payload", None)),
        "delivered_handlers": handled,
        "failed_handlers": owed,
        "status": model.Status.DELIVERED if complete else model.Status.PENDING,
        "delivered_at": now if complete else None,
        "attempts": 0,
        "max_attempts": event_outbox_max_attempts(),
        "next_retry_at": None if complete else now,
        "last_error": error_text,
    }
    try:
        _row, created = model.objects.get_or_create(event_id=event_id[:64], defaults=defaults)
    except Exception as exc:  # noqa: BLE001 出箱旁路失败不得阻断业务主流程
        _warn_enqueue_failure(event, exc)
        return False
    return bool(created)


def enqueue_domain_event(event: DomainEvent, report: EventDispatchReport | None = None) -> bool:
    """把领域事件写入出箱表；幂等（重复 ``event_id`` 返回 ``False``）.

    ``report`` 为 ``emit_event`` 的本地分发报告（直接调用时为 ``None``，按零订阅方入箱）。
    事务块内经 ``transaction.on_commit`` 延迟入箱并返回 ``True``（已排队）；非事务立即写入；
    关闭、DB 未就绪 / 未迁移或写入异常时返回 ``False``，绝不抛出。
    """

    if not event_outbox_enabled() or _get_outbox_model() is None:
        return False
    progress = _local_progress(event.name, report)
    try:
        from django.apps import apps
        from django.db import connection, transaction

        if apps.models_ready and connection.in_atomic_block:
            transaction.on_commit(lambda: _enqueue_now(event, progress))
            return True
    except Exception:  # noqa: BLE001 Django 未配置时按非事务立即入箱
        pass
    return _enqueue_now(event, progress)


def _empty_stats() -> dict[str, Any]:
    return {
        "ok": True,
        "disabled": False,
        "claimed": 0,
        "delivered": 0,
        "merged": 0,
        "failed": 0,
        "dead": 0,
        "pending_released": 0,
        "skipped_no_handlers": 0,
        "lease_reclaimed": 0,
        "cas_conflicts": 0,
        "conflicts": [],
        "errors": [],
    }


def _summarize_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]


def _retry_delay_seconds(attempts: int) -> int:
    base = event_outbox_retry_base_seconds()
    exponent = min(max(int(attempts) - 1, 0), 20)
    return int(min(base * (2**exponent), MAX_BACKOFF_SECONDS))


def _reclaim_expired_leases(model: Any, now: datetime, stats: dict[str, Any]) -> None:
    fencing.reclaim_expired_leases(model, now, stats, lease_seconds=event_outbox_lease_seconds())


def _claim_rows(model: Any, local: dict[str, frozenset[str]], limit: int, now: datetime, owner: str) -> list[Any]:
    """领取待投递行与补投窗口内的已投递行（都要求仍有本进程订阅方未处理）。"""

    rows = fencing.claim_rows(model, set(local), limit, now, owner, remaining=local)
    candidates = fencing.delivered_candidates(
        model,
        set(local),
        local,
        limit,
        now,
        window=event_outbox_delivered_rescan_seconds(),
    )
    return [*rows, *fencing.claim_delivered_rows(model, candidates, now, owner)]


def _release_unhandled_row(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> None:
    if fencing.release_unhandled(model, row, now, stats):
        stats["pending_released"] += 1
        stats["skipped_no_handlers"] += 1


def _record_failure(
    model: Any,
    row: Any,
    report: EventDispatchReport,
    now: datetime,
    stats: dict[str, Any],
    *,
    handlers: list[str],
    owed: list[str],
) -> None:
    error_text = "; ".join(report.errors) if report.errors else "dispatch failed"
    error_text = error_text[:MAX_ERROR_LENGTH]
    stats["failed"] += 1
    if report.errors:
        stats["errors"].append(f"{row.event_id}: {error_text}")
    dead = int(row.attempts or 0) >= int(row.max_attempts or 0)
    next_retry_at = None if dead else now + timedelta(seconds=_retry_delay_seconds(int(row.attempts or 1)))
    if not fencing.finish_failure(
        model,
        row,
        now,
        stats,
        error_text=error_text,
        dead=dead,
        next_retry_at=next_retry_at,
        handlers=handlers,
        owed=owed,
    ):
        return
    if dead:
        stats["dead"] += 1


def _process_row(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> None:
    """跳过已处理订阅方后分发，并按结果写回订阅方进度（CAS；晚到写回只记诊断）。"""

    event = DomainEvent(
        name=row.name,
        payload=row.payload,
        version=row.version,
        source=row.source,
        event_id=row.event_id,
        occurred_at=row.created_at.isoformat() if row.created_at else "",
    )
    done = _identities(getattr(row, "delivered_handlers", None))
    try:
        report = dispatch_event(event, skip=frozenset(done))
    except Exception as exc:  # noqa: BLE001 构造事件非法等异常按投递失败进入重试 / 死信
        report = EventDispatchReport(failed=1, errors=(_summarize_error(exc),))
    succeeded = [str(item) for item in report.delivered_handlers]
    owed_now = (
        [item for item in event_handler_identities(row.name) if item not in done and item not in succeeded]
        if report.failed
        else []
    )
    handlers = _merge_identities(done, succeeded)
    owed = _merge_identities(
        [item for item in _identities(getattr(row, "failed_handlers", None)) if item not in succeeded], owed_now
    )
    if report.failed:
        _record_failure(model, row, report, now, stats, handlers=handlers, owed=owed)
        return
    if not succeeded:
        _release_unhandled_row(model, row, now, stats)
    elif owed:
        if fencing.merge_progress(model, row, now, stats, handlers=handlers, owed=owed):
            stats["merged"] += 1
    elif fencing.mark_delivered(model, row, now, stats, handlers=handlers):
        if getattr(row, "claimed_from", model.Status.PENDING) == model.Status.DELIVERED:
            stats["merged"] += 1
        else:
            stats["delivered"] += 1


def local_handler_identities() -> dict[str, frozenset[str]]:
    """本进程订阅方身份表：事件名 → 订阅方身份集合（与分发报告同一套身份规则）。"""

    identities: dict[str, set[str]] = {}
    for registration in list_event_handlers():
        identities.setdefault(registration.name, set()).update(event_handler_identities(registration.name))
    return {name: frozenset(items) for name, items in identities.items()}


def dispatch_outbox(limit: int = 100, *, now: datetime | None = None, owner: str | None = None) -> dict[str, Any]:
    """投递出箱事件：领取 → 跳过已处理订阅方分发 → 写回进度（完成 / 合并 / 退避重试 / 死信）.

    只领取「本进程有同名订阅方且至少一个不在该行已处理集合里」的行；待投递行之外，
    最近补投窗口内创建的已投递行也会被检视，使只在别的进程注册的订阅方拿到事件。
    竞争消费由 ``select_for_update(skip_locked=True)`` 与租约围栏保证。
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
    local = local_handler_identities()
    if not local:
        return stats
    resolved_now = _resolve_now(now)
    lease_owner = str(owner or "").strip()[: fencing.MAX_LEASE_OWNER_LENGTH] or fencing.new_lease_owner()
    try:
        _reclaim_expired_leases(model, resolved_now, stats)
        rows = _claim_rows(model, local, limit, resolved_now, lease_owner)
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


def new_lease_owner() -> str:
    """生成一轮投递的所有者令牌（供循环命令退出时按租约清理）。"""

    return fencing.new_lease_owner()


def release_processing_leases(owner: str, *, now: datetime | None = None) -> int:
    """仅重置指定租约所有者的 processing 行，不影响其他处理者。"""

    model = _get_outbox_model()
    if model is None or not str(owner or "").strip():
        return 0
    return fencing.release_owner_leases(model, owner, _resolve_now(now))


def _throttled(kind: str, current: float, interval: float) -> bool:
    """按节流间隔判定 ``kind``（分派 / 清理）本次是否放行，并记录放行时刻。"""

    with _AUTO_DISPATCH_LOCK:
        last = _LAST_RUN.get(kind)
        if last is not None and current - last < interval:
            return False
        _LAST_RUN[kind] = current
        return True


def _maybe_purge_outbox(current: float) -> int:
    """自动分派顺带做保留期清理（独立节流间隔；失败只告警，返回删除条数）。"""

    if not _throttled("purge", current, event_outbox_purge_interval_seconds()):
        return 0
    try:
        from devtools.services.plugin_lifecycle_retention import maybe_prune_lifecycle_events

        maybe_prune_lifecycle_events()
    except Exception:  # noqa: BLE001 生命周期事件清理失败不得影响出箱清理
        logger.warning("包生命周期事件保留期清理失败（已忽略）", exc_info=True)
    try:
        return purge_delivered_outbox()
    except Exception:  # noqa: BLE001 保留期清理失败不得影响自动分派
        logger.warning("领域事件出箱保留期清理失败（已忽略）", exc_info=True)
        return 0


def reset_auto_dispatch_state() -> None:
    """清零自动分派与自动清理的节流时间戳（测试隔离用；幂等）。"""

    with _AUTO_DISPATCH_LOCK:
        _LAST_RUN.clear()


def maybe_dispatch_outbox(limit: int = 20) -> dict[str, Any] | None:
    """按节流间隔触发自动分派（关闭或未到间隔返回 ``None``），并顺带做保留期清理."""

    if not event_outbox_enabled():
        return None
    current = time.monotonic()
    if not _throttled("dispatch", current, event_outbox_dispatch_interval_seconds()):
        return None
    purged = _maybe_purge_outbox(current)
    stats = dispatch_outbox(limit=limit)
    if purged:
        stats["purged"] = purged
    return stats
