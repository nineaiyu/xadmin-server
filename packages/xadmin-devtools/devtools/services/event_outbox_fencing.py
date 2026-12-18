#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱的租约围栏存储原语（owner / epoch + CAS 写回）.

每次领取生成独立的 ``lease_owner`` 并递增 ``epoch``；回收过期租约同样递增
``epoch`` 并清空 ``lease_owner``。完成、重试、死信与释放写回都带
``(status=processing, attempts, epoch, lease_owner)`` 条件，旧处理者晚到时条件
不成立，只记录诊断（``cas_conflicts`` / ``conflicts``），不覆盖当前状态。
"""

from __future__ import annotations

import os
import socket
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from django.db.models import F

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


def reclaim_expired_leases(model: Any, now: datetime, stats: dict[str, Any], *, lease_seconds: int) -> None:
    cutoff = now - timedelta(seconds=lease_seconds)
    stale_ids = list(
        model.objects.filter(status=model.Status.PROCESSING, updated_at__lt=cutoff).values_list("id", flat=True)[:1000]
    )
    if not stale_ids:
        return
    released = model.objects.filter(
        pk__in=stale_ids,
        status=model.Status.PROCESSING,
        updated_at__lt=cutoff,
    ).update(
        status=model.Status.PENDING,
        next_retry_at=now,
        epoch=F("epoch") + 1,
        lease_owner="",
        updated_at=now,
    )
    stats["lease_reclaimed"] += int(released)


def claim_rows(model: Any, handler_names: set[str], limit: int, now: datetime, owner: str) -> list[Any]:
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
            epoch=F("epoch") + 1,
            lease_owner=owner,
            updated_at=now,
        )
    return list(model.objects.filter(pk__in=pks).order_by("created_at", "id"))


def mark_delivered(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> bool:
    return _cas_update(
        model,
        row,
        now,
        stats,
        status=model.Status.DELIVERED,
        delivered_at=now,
        last_error="",
        next_retry_at=None,
    )


def release_unhandled(model: Any, row: Any, now: datetime, stats: dict[str, Any]) -> bool:
    return _cas_update(
        model,
        row,
        now,
        stats,
        status=model.Status.PENDING,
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
) -> bool:
    updates: dict[str, Any] = {
        "status": model.Status.DEAD if dead else model.Status.PENDING,
        "last_error": error_text,
        "next_retry_at": None if dead else next_retry_at,
    }
    return _cas_update(model, row, now, stats, **updates)


def release_owner_leases(model: Any, owner: str, now: datetime) -> int:
    """仅重置指定租约所有者仍处于 processing 的行（尝试次数保留、epoch 递增）。"""

    text = str(owner or "")
    if not text:
        return 0
    updated = model.objects.filter(status=model.Status.PROCESSING, lease_owner=text).update(
        status=model.Status.PENDING,
        next_retry_at=now,
        epoch=F("epoch") + 1,
        lease_owner="",
        updated_at=now,
    )
    return int(updated or 0)
