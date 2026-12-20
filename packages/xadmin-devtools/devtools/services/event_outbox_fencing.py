#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱的租约围栏存储原语（owner / epoch + CAS 写回）.

每次领取生成独立的 ``lease_owner`` 并递增 ``epoch``；回收过期租约同样递增
``epoch`` 并清空 ``lease_owner``。完成、重试、死信与释放写回都带
``(status=processing, attempts, epoch, lease_owner)`` 条件，旧处理者晚到时条件
不成立，只记录诊断（``cas_conflicts`` / ``conflicts``），不覆盖当前状态。

领取按订阅方判重：``claim_rows`` 领取待投递（``pending``）行、``claim_delivered_rows``
按主键领取已投递（``delivered``）行做跨进程补投，两者都只取「已处理集合尚未覆盖本进程
订阅方」的行（``remaining``：事件名 → 本进程订阅方身份集合）。写回带上订阅方进度：
``mark_delivered`` / ``finish_failure`` 更新已处理与待重试身份，``merge_progress`` 只合并
进度、不终结行；释放与过期回收把行放回静止状态（已投递且无欠重试订阅方回到 ``delivered``）。
"""

from __future__ import annotations

import os
import socket
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from django.db.models import F, Q

from common.utils import get_logger

logger = get_logger(__name__)

MAX_LEASE_OWNER_LENGTH = 64


def new_lease_owner() -> str:
    """生成本进程本轮投递唯一的所有者令牌（适配模型列宽）。"""

    host = socket.gethostname()[:20]
    token = f"{host}:{os.getpid()}:{uuid4().hex[:24]}"
    return token[:MAX_LEASE_OWNER_LENGTH]


def fencing_filter(model: Any, row: Any) -> dict[str, Any]:
    return {
        "pk": row.pk,
        "status": model.Status.PROCESSING,
        "attempts": int(row.attempts or 0),
        "epoch": int(getattr(row, "epoch", 0) or 0),
        "lease_owner": str(getattr(row, "lease_owner", "") or ""),
    }


def _record_conflict(row: Any, stats: dict[str, Any]) -> None:
    stats["cas_conflicts"] = int(stats.get("cas_conflicts", 0)) + 1
    conflicts = stats.setdefault("conflicts", [])
    conflicts.append(str(getattr(row, "event_id", row.pk)))
    logger.warning(
        "领域事件出箱忽略过期写回：event_id=%s attempts=%s epoch=%s owner=%s",
        getattr(row, "event_id", ""),
        getattr(row, "attempts", None),
        getattr(row, "epoch", None),
        getattr(row, "lease_owner", ""),
    )


def _cas_update(model: Any, row: Any, now: datetime, stats: dict[str, Any], **updates: Any) -> bool:
    updates.setdefault("lease_owner", "")
    updated = model.objects.filter(**fencing_filter(model, row)).update(updated_at=now, **updates)
    if updated:
        return True
    _record_conflict(row, stats)
    return False


def resting_status(model: Any, row: Any) -> str:
    """释放 / 回收后行应回到的静止状态：已投递且无欠重试订阅方回到 delivered，否则 pending."""

    if getattr(row, "delivered_at", None) is not None and not str(getattr(row, "last_error", "") or ""):
        return str(model.Status.DELIVERED)
    return str(model.Status.PENDING)


def _release_to_resting(model: Any, stale: Any, now: datetime) -> int:
    """把不再被持有租约的 processing 行按静止状态放回（已投递行不因一次中断降回 pending）。"""

    released = int(
        stale.filter(delivered_at__isnull=False, last_error="").update(
            status=model.Status.DELIVERED,
            next_retry_at=None,
            epoch=F("epoch") + 1,
            lease_owner="",
            updated_at=now,
        )
        or 0
    )
    released += int(
        stale.filter(Q(delivered_at__isnull=True) | ~Q(last_error="")).update(
            status=model.Status.PENDING,
            next_retry_at=now,
            epoch=F("epoch") + 1,
            lease_owner="",
            updated_at=now,
        )
        or 0
    )
    return released


def reclaim_expired_leases(model: Any, now: datetime, stats: dict[str, Any], *, lease_seconds: int) -> None:
    cutoff = now - timedelta(seconds=lease_seconds)
    stale = model.objects.filter(status=model.Status.PROCESSING, updated_at__lt=cutoff)
    stale_ids = list(stale.values_list("id", flat=True)[:1000])
    if not stale_ids:
        return
    released = _release_to_resting(
        model,
        model.objects.filter(pk__in=stale_ids, status=model.Status.PROCESSING, updated_at__lt=cutoff),
        now,
    )
    stats["lease_reclaimed"] += released


def unhandled_condition(remaining: Mapping[str, Collection[str]] | None) -> Q | None:
    """「已处理集合未覆盖本进程某订阅方」的行过滤条件：``NOT(delivered_handlers ⊇ remaining[name])``."""

    if not remaining:
        return None
    candidates = Q()
    for name, identities in remaining.items():
        all_handled = Q()
        for identity in identities:
            all_handled &= Q(delivered_handlers__contains=[identity])
        candidates |= Q(name=name) & ~all_handled
    return candidates


def _claim_pks(model: Any, pks: list[Any], now: datetime, owner: str, *, claimed_from: str) -> list[Any]:
    if not pks:
        return []
    model.objects.filter(pk__in=pks, status=claimed_from).update(
        status=model.Status.PROCESSING,
        attempts=F("attempts") + 1,
        epoch=F("epoch") + 1,
        lease_owner=owner,
        updated_at=now,
    )
    rows = list(model.objects.filter(pk__in=pks).order_by("created_at", "id"))
    for row in rows:
        row.claimed_from = claimed_from
    return rows


def claim_rows(
    model: Any,
    handler_names: Collection[str],
    limit: int,
    now: datetime,
    owner: str,
    *,
    remaining: Mapping[str, Collection[str]] | None = None,
) -> list[Any]:
    """领取待投递行；给出 ``remaining`` 时只领取仍有本进程订阅方未处理的行."""

    from django.db import transaction

    with transaction.atomic():
        queryset = model.objects.select_for_update(skip_locked=True).filter(
            status=model.Status.PENDING, name__in=handler_names
        )
        condition = unhandled_condition(remaining)
        if condition is not None:
            queryset = queryset.filter(condition)
        pks = list(
            queryset.filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
            .order_by("created_at", "id")
            .values_list("id", flat=True)[: max(int(limit), 0)]
        )
        return _claim_pks(model, pks, now, owner, claimed_from=model.Status.PENDING)


def delivered_candidates(
    model: Any,
    handler_names: Collection[str],
    remaining: Mapping[str, Collection[str]] | None,
    limit: int,
    now: datetime,
    *,
    window: float,
) -> list[Any]:
    """最近 ``window`` 秒创建、已投递且仍有本进程订阅方未处理的行主键（跨进程补投候选）."""

    condition = unhandled_condition(remaining)
    if window <= 0 or condition is None:
        return []
    cutoff = now - timedelta(seconds=window)
    return list(
        model.objects.filter(status=model.Status.DELIVERED, name__in=handler_names, created_at__gt=cutoff)
        .filter(condition)
        .order_by("created_at", "id")
        .values_list("id", flat=True)[: max(int(limit), 0)]
    )


def claim_delivered_rows(model: Any, pks: Collection[Any], now: datetime, owner: str) -> list[Any]:
    """按主键领取仍处于 delivered 的行（扫描后已被他方改动的行跳过）."""

    from django.db import transaction

    pks = list(pks)
    if not pks:
        return []
    with transaction.atomic():
        locked = list(
            model.objects.select_for_update(skip_locked=True)
            .filter(pk__in=pks, status=model.Status.DELIVERED)
            .order_by("created_at", "id")
            .values_list("id", flat=True)
        )
        return _claim_pks(model, locked, now, owner, claimed_from=model.Status.DELIVERED)


def mark_delivered(
    model: Any, row: Any, now: datetime, stats: dict[str, Any], *, handlers: list[str] | None = None
) -> bool:
    """标记投递完成（保留首次投递时间；可选写入已处理订阅方身份）."""

    updates: dict[str, Any] = {
        "status": model.Status.DELIVERED,
        "delivered_at": getattr(row, "delivered_at", None) or now,
        "last_error": "",
        "next_retry_at": None,
    }
    if handlers is not None:
        updates["delivered_handlers"] = handlers
        updates["failed_handlers"] = []
    return _cas_update(model, row, now, stats, **updates)


def merge_progress(
    model: Any, row: Any, now: datetime, stats: dict[str, Any], *, handlers: list[str], owed: list[str]
) -> bool:
    """只合并订阅方进度、不终结行：保持 pending、归还本次领取计入的尝试次数与重试计划."""

    return _cas_update(
        model,
        row,
        now,
        stats,
        status=model.Status.PENDING,
        attempts=max(int(row.attempts or 0) - 1, 0),
        delivered_handlers=handlers,
        failed_handlers=owed,
    )


def release_unhandled(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> bool:
    return _cas_update(
        model,
        row,
        now,
        stats,
        status=resting_status(model, row),
        attempts=max(int(row.attempts or 0) - 1, 0),
        next_retry_at=None,
    )


def finish_failure(
    model: Any,
    row: Any,
    now: datetime,
    stats: dict[str, Any],
    *,
    error_text: str,
    dead: bool,
    next_retry_at: datetime | None,
    handlers: list[str] | None = None,
    owed: list[str] | None = None,
) -> bool:
    updates: dict[str, Any] = {
        "status": model.Status.DEAD if dead else model.Status.PENDING,
        "last_error": error_text,
        "next_retry_at": None if dead else next_retry_at,
    }
    if handlers is not None:
        updates["delivered_handlers"] = handlers
    if owed is not None:
        updates["failed_handlers"] = owed
    return _cas_update(model, row, now, stats, **updates)


def release_owner_leases(model: Any, owner: str, now: datetime) -> int:
    """仅重置指定租约所有者仍处于 processing 的行（尝试次数保留、epoch 递增）。"""

    text = str(owner or "")
    if not text:
        return 0
    return _release_to_resting(model, model.objects.filter(status=model.Status.PROCESSING, lease_owner=text), now)
