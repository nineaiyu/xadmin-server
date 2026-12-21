#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""监控面板指标采集（MonitorViewSet 与 WS 实时推送共用，保证口径一致）。

全部为同步函数：HTTP action 直接调用；WS 消费者以 database_sync_to_async
（线程池）包裹执行，避免 psutil/inspect 的阻塞调用卡住事件循环。

实现按职责分文件：采集器在 :mod:`metrics_collect`（主机 / 服务 / Redis / Celery /
慢请求 / 任务健康度），健康总览评分在 :mod:`metrics_health`；本模块保留心跳快照
读取，并再导出全部公开函数与阈值常量，统一经 ``ops_monitor.services.monitor.metrics``
导入。
"""

from typing import Any

from .metrics_collect import SLOW_REQUEST_LIMIT as SLOW_REQUEST_LIMIT
from .metrics_collect import SLOW_REQUEST_WINDOW_HOURS as SLOW_REQUEST_WINDOW_HOURS
from .metrics_collect import TASK_HEALTH_MIN_SAMPLE as TASK_HEALTH_MIN_SAMPLE
from .metrics_collect import TASK_HEALTH_RECENT_FAILURES as TASK_HEALTH_RECENT_FAILURES
from .metrics_collect import TASK_HEALTH_TOP_TASKS as TASK_HEALTH_TOP_TASKS
from .metrics_collect import TASK_HEALTH_WINDOW_DAYS as TASK_HEALTH_WINDOW_DAYS
from .metrics_collect import collect_celery_status as collect_celery_status
from .metrics_collect import collect_live_metrics as collect_live_metrics
from .metrics_collect import collect_redis_info as collect_redis_info
from .metrics_collect import collect_services as collect_services
from .metrics_collect import collect_slow_requests as collect_slow_requests
from .metrics_collect import collect_task_health as collect_task_health
from .metrics_health import collect_health_summary as collect_health_summary

MONITOR_TREND_POINTS = 60


def collect_latest_and_trend() -> Any:
    """心跳表最新值 + 最近趋势（ops_monitor.Monitor 30s 落盘）。"""
    from ops_monitor.models import Monitor

    latest = Monitor.objects.order_by("-created_time").first()
    trend = list(
        Monitor.objects.order_by("-created_time").values(
            "cpu_percent", "cpu_load", "memory_used", "disk_used", "created_time"
        )[:MONITOR_TREND_POINTS]
    )[::-1]
    return (
        {
            "cpu_percent": latest.cpu_percent,
            "cpu_load": latest.cpu_load,
            "memory_used": latest.memory_used,
            "disk_used": latest.disk_used,
            "boot_time": latest.boot_time,
            "created_time": latest.created_time,
        }
        if latest
        else None
    ), trend
