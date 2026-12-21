#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""系统健康总览评分：资源阈值分档 + 服务探测 + 告警计数 → 总状态与健康分。

评分口径与采集口径分离：本模块只消费 :mod:`metrics_collect` 的结果（也可由调用方
传入已采集的 live / services 复用），不重复探测。
"""

from typing import Any

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy

from .metrics_collect import collect_live_metrics, collect_services

# 健康总览评分：资源项按超阈值程度分档（≤阈值 healthy / 超阈值 warning /
# 超阈值 20% critical）；服务项 DB/Redis 失败为 critical，Celery 未探测到
# worker 降为 warning（后台任务离线不阻断核心服务，避免常亮红旗）。
HEALTH_CRITICAL_RATIO = 1.2
HEALTH_RESOURCE_PENALTY = {"warning": 8, "critical": 20}
HEALTH_SERVICE_PENALTY = {"warning": 10, "critical": 25}
# 资源项文案用 gettext_lazy 在模块层登记：既保证取当前语言，也让 makemessages
# 能静态识别这些 msgid（写成裸字符串再由 _() 动态翻译会被判成废弃条目）
HEALTH_LABELS = {
    "cpu_percent": (gettext_lazy("CPU usage"), "%"),
    "cpu_load": (gettext_lazy("CPU load"), ""),
    "memory_used": (gettext_lazy("Memory usage"), "%"),
    "disk_used": (gettext_lazy("Disk usage"), "%"),
}


def _resource_entry(key: Any, value: Any, threshold: Any) -> Any:
    label, unit = HEALTH_LABELS[key]
    try:
        value = round(float(value), 2)
    except (TypeError, ValueError):
        value = None
    if value is None or not threshold:
        status = "unknown"
    elif value >= float(threshold) * HEALTH_CRITICAL_RATIO:
        status = "critical"
    elif value >= float(threshold):
        status = "warning"
    else:
        status = "healthy"
    return {
        "key": key,
        "group": "resource",
        "label": str(label),
        "value": value,
        "unit": unit,
        "threshold": threshold,
        "status": status,
    }


def _service_entry(key: Any, label: Any, probe: Any, degraded: Any = False, skipped: Any = False) -> Any:
    probe = probe or {}
    ok = bool(probe.get("status"))
    if skipped:
        status = "unknown"
    elif ok:
        status = "healthy"
    elif degraded:
        status = "warning"
    else:
        status = "critical"
    return {
        "key": key,
        "group": "service",
        "label": str(label),
        "status": status,
        "cost": probe.get("cost"),
    }


def collect_health_summary(live: Any = None, services: Any = None, celery_skipped: Any = None) -> Any:
    """系统健康总览：资源阈值分档 + 服务探测 + 告警计数 → 总状态与健康分。

    live/services 允许调用方复用已采集结果（overview 与 WS panel 帧各采一次）。
    """

    # 阈值对账：pubsub 丢消息时本进程 settings 仍是旧阈值，展示前先回读
    from django.utils.translation import gettext as _

    from common.notifications import reconcile_monitor_thresholds
    from ops_monitor.services.monitor.events import alert_counts

    reconcile_monitor_thresholds()
    if live is None:
        live = collect_live_metrics()
    if services is None:
        services = collect_services()
    if celery_skipped is None:
        celery_skipped = bool(getattr(settings, "HEALTH_CHECK_SKIP_CELERY", False))
    live = live or {}

    # 服务名在调用处就地取词条：动态传入 `_()` 的字符串无法被词条门禁扫描到
    items = [
        _resource_entry("cpu_percent", live.get("cpu_percent"), settings.SECURITY_MONITOR_CPU_PERCENT_MAX),
        _resource_entry("cpu_load", live.get("cpu_load"), settings.SECURITY_MONITOR_CPU_LOAD_MAX),
        _resource_entry("memory_used", live.get("memory_used"), settings.SECURITY_MONITOR_MEMORY_USED_MAX),
        _resource_entry("disk_used", live.get("disk_used"), settings.SECURITY_MONITOR_DISK_USED_MAX),
        _service_entry("db", _("Database"), services.get("db")),
        _service_entry("redis", _("Redis cache"), services.get("redis")),
        _service_entry("celery", _("Celery"), services.get("celery"), degraded=True, skipped=celery_skipped),
    ]

    penalty = 0
    for entry in items:
        if entry["status"] == "unknown":
            continue
        if entry["group"] == "service":
            penalty += HEALTH_SERVICE_PENALTY.get(entry["status"], 0)
        else:
            penalty += HEALTH_RESOURCE_PENALTY.get(entry["status"], 0)
    statuses = {entry["status"] for entry in items}
    if "critical" in statuses:
        overall = "critical"
    elif "warning" in statuses:
        overall = "warning"
    else:
        overall = "healthy"
    return {
        "status": overall,
        "score": max(0, 100 - penalty),
        "items": items,
        "alerts": alert_counts(),
        "checked_at": timezone.localtime(timezone.now()).isoformat(),
    }
