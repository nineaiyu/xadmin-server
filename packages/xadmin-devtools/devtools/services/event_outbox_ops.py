#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱运维面：列表 / 死信查询 / 死信回放 / 已投递行保留期清理.

与 :mod:`devtools.services.event_outbox`（入箱与分派）拆分以满足单文件行数门禁；
对外仍从 ``event_outbox`` 再导出同名函数，CLI 与调用方导入路径不变。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

#: 单次保留期清理删除的行数上限（分批删除，避免长事务）
PURGE_BATCH = 5000


def _serialize_row(row: Any) -> dict[str, Any]:
    return {
        "event_id": row.event_id,
        "name": row.name,
        "version": row.version,
        "source": row.source,
        "payload": row.payload,
        "status": row.status,
        "delivered_handlers": list(getattr(row, "delivered_handlers", None) or []),
        "failed_handlers": list(getattr(row, "failed_handlers", None) or []),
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

    from devtools.services.event_outbox import _get_outbox_model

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
    """回放死信：仅 ``dead`` 行改回 ``pending``，清空 ``last_error`` 并立即允许重试.

    ``reset_attempts=True`` 时尝试次数归零（默认）；已处理订阅方集合保留（只重试欠重试的
    订阅方）；返回是否更新了记录。
    """

    from devtools.services.event_outbox import _get_outbox_model, _resolve_now

    model = _get_outbox_model()
    text = str(event_id or "").strip()
    if model is None or not text:
        return False
    now = _resolve_now(None)
    updates: dict[str, Any] = {
        "status": model.Status.PENDING,
        "next_retry_at": now,
        "last_error": "",
        "delivered_at": None,
        "updated_at": now,
    }
    if reset_attempts:
        updates["attempts"] = 0
    updated = model.objects.filter(event_id=text, status=model.Status.DEAD).update(**updates)
    return int(updated) > 0


def purge_delivered_outbox(older_than_days: int | None = None) -> int:
    """清理已投递且超过保留天数的出箱记录，返回删除条数.

    ``older_than_days`` 缺省读 ``XADMIN_EVENT_OUTBOX_RETENTION_DAYS``（默认 7 天）；``dead`` 行
    按设计保留，``pending`` 行不由本函数清理。
    """

    from django.db.models import Q

    from devtools.services.event_outbox import _get_outbox_model, _resolve_now
    from devtools.services.event_outbox_config import event_outbox_retention_days

    model = _get_outbox_model()
    if model is None:
        return 0
    days = event_outbox_retention_days() if older_than_days is None else int(older_than_days)
    cutoff: datetime = _resolve_now(None) - timedelta(days=max(days, 0))
    doomed = list(
        model.objects.filter(status=model.Status.DELIVERED)
        .filter(Q(delivered_at__lt=cutoff) | Q(delivered_at__isnull=True, updated_at__lt=cutoff))
        .values_list("pk", flat=True)[:PURGE_BATCH]
    )
    if not doomed:
        return 0
    deleted, _ = model.objects.filter(pk__in=doomed).delete()
    return int(deleted or 0)
