#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运维监控的 AI 动作声明（只读监控查询，随 ops 模块裁剪）。

声明式动作复用既有监控接口（``/api/system/monitor/*``），停用 ops 模块后不再
出现在 AI 动作目录、也不可执行。
"""

from django.utils.translation import gettext_lazy as _

from ai.contracts import IN_QUERY, api_action

MONITOR_PATH = "/api/system/monitor"

AI_ACTIONS = {
    # ---- 运维监控（只读；随 ops 模块裁剪） ----
    "monitor.overview": api_action(
        key="monitor.overview",
        label=_("Show system monitor overview"),
        description=_("Host metrics, trends and health status from the system monitor"),
        method="GET",
        path=f"{MONITOR_PATH}/overview",
        params={},
        modules=("ops",),
    ),
    "monitor.services": api_action(
        key="monitor.services",
        label=_("Check service health"),
        description=_("Health of DB / Redis / Celery services from the system monitor"),
        method="GET",
        path=f"{MONITOR_PATH}/services",
        params={},
        modules=("ops",),
    ),
    "monitor.celery": api_action(
        key="monitor.celery",
        label=_("Show Celery workers and queues"),
        description=_("Celery worker status and queue backlog from the system monitor"),
        method="GET",
        path=f"{MONITOR_PATH}/celery",
        params={},
        modules=("ops",),
    ),
    "monitor.task_health": api_action(
        key="monitor.task_health",
        label=_("Show task health"),
        description=_("Background task execution health (success rate, failures) from the system monitor"),
        method="GET",
        path=f"{MONITOR_PATH}/task-health",
        params={},
        modules=("ops",),
    ),
    "monitor.slow": api_action(
        key="monitor.slow",
        label=_("Show slow requests"),
        description=_("Top slow HTTP requests from the system monitor"),
        method="GET",
        path=f"{MONITOR_PATH}/slow",
        params={},
        modules=("ops",),
    ),
    "monitor.events": api_action(
        key="monitor.events",
        label=_("Show monitor alerts and failed requests"),
        description=_("Recent monitor alerts, abnormal requests and failed tasks from the system monitor"),
        method="GET",
        path=f"{MONITOR_PATH}/events",
        params={},
        modules=("ops",),
    ),
    "monitor.thresholds": api_action(
        key="monitor.thresholds",
        label=_("Show alert thresholds"),
        description=_("Current monitor alert thresholds (read-only; use the monitor page to change)"),
        method="GET",
        path=f"{MONITOR_PATH}/thresholds",
        params={},
        modules=("ops",),
    ),
    "monitor.history": api_action(
        key="monitor.history",
        label=_("Show monitor history"),
        description=_("Resource metric history with range and aggregation interval; compare with the previous window"),
        method="GET",
        path=f"{MONITOR_PATH}/history",
        params={
            "range": {
                "type": "enum",
                "values": ["1h", "6h", "24h", "7d", "30d"],
                "default": "24h",
                "in": IN_QUERY,
                "description": "Time range, default 24h",
            },
            "interval": {
                "type": "enum",
                "values": ["auto", "1m", "5m", "15m", "1h", "1d"],
                "default": "auto",
                "in": IN_QUERY,
                "description": "Aggregation interval, default auto",
            },
        },
        modules=("ops",),
    ),
}
