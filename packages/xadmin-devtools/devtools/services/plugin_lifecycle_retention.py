#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包生命周期事件保留期清理（按天数分批删除旧事件）.

inprocess 授权状态已物化到 ``RuntimeInprocessOptIn``，清理旧事件不再丢失授权；
``activate`` 等事件采用同一保留期策略（近期保留，旧记录按批删除）。保留天数由
``XADMIN_PLUGIN_LIFECYCLE_EVENT_RETENTION_DAYS`` 配置，默认 30 天。
"""

from __future__ import annotations

import os
from datetime import timedelta

from common.utils import get_logger

logger = get_logger(__name__)

LIFECYCLE_EVENT_RETENTION_DAYS_ENV = "XADMIN_PLUGIN_LIFECYCLE_EVENT_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 30
PRUNE_BATCH = 5000


def lifecycle_event_retention_days() -> int:
    """生命周期事件保留天数（非负整数，0 表示全部过期；非法 / 负值回落默认 30 天）."""

    raw = os.environ.get(LIFECYCLE_EVENT_RETENTION_DAYS_ENV, "").strip()
    if not raw:
        return DEFAULT_RETENTION_DAYS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RETENTION_DAYS
    return value if value >= 0 else DEFAULT_RETENTION_DAYS


def prune_lifecycle_events(older_than_days: int | None = None) -> int:
    """删除超过保留期的生命周期事件，返回实际删除条数（分批限制单次事务）."""

    days = lifecycle_event_retention_days() if older_than_days is None else max(int(older_than_days), 0)
    try:
        from django.utils import timezone

        from devtools.models import PackageLifecycleEvent

        cutoff = timezone.now() - timedelta(days=days)
        pks = list(
            PackageLifecycleEvent.objects.filter(created_at__lt=cutoff).values_list("pk", flat=True)[:PRUNE_BATCH]
        )
        if not pks:
            return 0
        deleted, _detail = PackageLifecycleEvent.objects.filter(pk__in=pks).delete()
        return int(deleted or 0)
    except Exception as exc:  # noqa: BLE001 事件清理是旁路，失败仅告警
        logger.warning("清理包生命周期事件失败（已忽略）：%s", str(exc))
        return 0


def maybe_prune_lifecycle_events() -> int:
    """周期维护入口调用的容错清理包装."""

    return prune_lifecycle_events()


__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "LIFECYCLE_EVENT_RETENTION_DAYS_ENV",
    "lifecycle_event_retention_days",
    "maybe_prune_lifecycle_events",
    "prune_lifecycle_events",
]
