#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""监控告警记录与事件查询（日志与事件记录面板的数据源）。

三类事件：
- alert：资源告警记录（ops_monitor.MonitorAlert 状态跃迁流水，firing/resolved）；
- error：异常请求（OperationLog 业务码非 1000，与操作日志页 error_status 同口径）；
- task：任务失败（TaskExecution FAILURE/REVOKED，与任务健康度互补的明细视图）。
"""

import datetime
from typing import Any

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.core.response import API_SUCCESS_CODE
from common.utils import get_logger

logger = get_logger(__name__)

# 事件查询时间范围（键 → 秒）
EVENT_RANGES = {"1h": 3600, "24h": 86400, "7d": 604800, "30d": 2592000}
DEFAULT_EVENT_RANGE = "24h"
ALERT_LIMIT = 200
EVENT_LIMIT = 50
# 分页参数上限：防止一次请求拉全表；超出按该值收敛，截断在响应中如实标注
MAX_PAGE_LIMIT = 1000
# 报表导出按块循环取数：导出全量（不静默截断）且单次查询行数有界
EXPORT_CHUNK_SIZE = 1000
ALERT_ITEMS = ("cpu_percent", "cpu_load", "memory_used", "disk_used")


def resolve_hours(range_key: Any, default_key: Any = DEFAULT_EVENT_RANGE) -> Any:
    seconds = EVENT_RANGES.get(range_key, EVENT_RANGES[default_key])
    return seconds / 3600


def _page_params(limit: Any, offset: Any, default: Any) -> Any:
    """分页参数收敛：非法/非正数回退默认页大小，limit 封顶，offset 非负。"""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = default
    if limit <= 0:
        limit = default
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    return min(limit, MAX_PAGE_LIMIT), offset


def _paged_result(queryset: Any, values_fields: Any, order_by: Any, limit: Any, offset: Any) -> Any:
    """通用分页取数：返回 results/total/truncated，截断不再静默。"""
    rows = list(queryset.order_by(*order_by).values(*values_fields)[offset : offset + limit])
    total = queryset.count()
    return {"results": rows, "total": total, "truncated": offset + len(rows) < total}


def alert_counts() -> Any:
    """告警计数（面板角标）：未恢复数 / 24h 新增与恢复数。

    三个指标由一条条件聚合（``Count(filter=...)``）产出：逐指标各一条 COUNT 属
    固定次数的重复 SQL，合并后与指标数无关；时间窗口口径（24h）不变。
    """
    from django.db.models import Count, Q

    from ops_monitor.models import MonitorAlert

    now = timezone.now()
    day_ago = now - datetime.timedelta(hours=24)
    counts = MonitorAlert.objects.aggregate(
        firing=Count("pk", filter=Q(status=MonitorAlert.Status.FIRING)),
        total_24h=Count("pk", filter=Q(last_time__gte=day_ago)),
        resolved_24h=Count("pk", filter=Q(status=MonitorAlert.Status.RESOLVED, resolved_time__gte=day_ago)),
    )
    return counts


def collect_alerts(
    status: Any = None, item: Any = None, range_key: Any = "7d", limit: Any = ALERT_LIMIT, offset: Any = 0
) -> Any:
    """告警记录查询（默认近 7 天，按最近命中时间倒序；total/truncated 支撑分页）。"""
    from ops_monitor.models import MonitorAlert

    deadline = timezone.now() - datetime.timedelta(seconds=EVENT_RANGES.get(range_key, 604800))
    queryset = MonitorAlert.objects.filter(last_time__gte=deadline)
    if status in MonitorAlert.Status.values:
        queryset = queryset.filter(status=status)
    if item in ALERT_ITEMS:
        queryset = queryset.filter(item=item)
    limit, offset = _page_params(limit, offset, ALERT_LIMIT)
    data = _paged_result(
        queryset,
        (
            "pk",
            "item",
            "status",
            "value",
            "threshold",
            "message",
            "count",
            "first_time",
            "last_time",
            "resolved_time",
        ),
        ("-last_time", "-pk"),
        limit,
        offset,
    )
    data["counts"] = alert_counts()
    return data


def collect_error_events(range_key: Any = DEFAULT_EVENT_RANGE, limit: Any = EVENT_LIMIT, offset: Any = 0) -> Any:
    """异常请求：业务码非 1000 的操作日志（慢请求另有独立面板）。"""
    from audit.contracts import OperationLog

    deadline = timezone.now() - datetime.timedelta(seconds=EVENT_RANGES.get(range_key, 86400))
    # 业务码为空的行按成功处理：非 JSON 响应（如 xlsx 导出）落库时没有业务码，而
    # ``exclude()`` 不会排除 NULL（Django 生成 ``NOT (status_code = 1000 AND ... IS NOT NULL)``），
    # 不显式判空会让这些成功请求整批出现在「异常请求」面板里。口径与操作日志页的
    # ``error_status`` 过滤、日志清理保留策略一致：未写入业务码 ≠ 失败。
    queryset = OperationLog.objects.filter(created_time__gte=deadline, status_code__isnull=False).exclude(
        status_code=API_SUCCESS_CODE
    )
    limit, offset = _page_params(limit, offset, EVENT_LIMIT)
    return _paged_result(
        queryset,
        (
            "pk",
            "module",
            "path",
            "method",
            "status_code",
            "response_code",
            "exec_time",
            "ipaddress",
            "creator__username",
            "created_time",
        ),
        ("-created_time", "-pk"),
        limit,
        offset,
    )


def collect_task_events(range_key: Any = DEFAULT_EVENT_RANGE, limit: Any = EVENT_LIMIT, offset: Any = 0) -> Any:
    """任务失败事件（FAILURE / REVOKED 终态明细）。"""
    from task.contracts import TaskExecution

    deadline = timezone.now() - datetime.timedelta(seconds=EVENT_RANGES.get(range_key, 86400))
    queryset = TaskExecution.objects.filter(
        date_finished__gte=deadline,
        status__in=[TaskExecution.Status.FAILURE, TaskExecution.Status.REVOKED],
    )
    limit, offset = _page_params(limit, offset, EVENT_LIMIT)
    return _paged_result(
        queryset,
        ("pk", "name", "status", "date_start", "date_finished"),
        ("-date_finished", "-pk"),
        limit,
        offset,
    )


def collect_events(kind: Any = "alert", range_key: Any = DEFAULT_EVENT_RANGE, **kwargs: Any) -> Any:
    """统一事件入口：kind=alert|error|task；limit/offset 分页，响应带 total/truncated。"""
    limit = kwargs.get("limit")
    offset = kwargs.get("offset") or 0
    if kind == "error":
        return collect_error_events(range_key=range_key, limit=limit, offset=offset)
    if kind == "task":
        return collect_task_events(range_key=range_key, limit=limit, offset=offset)
    return collect_alerts(
        status=kwargs.get("status"), item=kwargs.get("item"), range_key=range_key, limit=limit, offset=offset
    )


def _fmt_time(value: Any) -> Any:
    if not value:
        return ""
    if isinstance(value, datetime.datetime):
        if timezone.is_aware(value):
            return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S")
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)[:19].replace("T", " ")


def alert_export_columns() -> Any:
    """告警导出的标题与表头（与流式行映射同源）。"""
    return str(_("Monitor alerts")), [
        str(_("Alert item")),
        str(_("Status")),
        str(_("Trigger value")),
        str(_("Threshold")),
        str(_("Hit count")),
        str(_("First time")),
        str(_("Last time")),
        str(_("Resolved time")),
        str(_("Message")),
    ]


def _alert_export_row(row: Any, item_labels: Any, status_labels: Any) -> Any:
    return [
        str(item_labels.get(row["item"], row["item"])),
        str(status_labels.get(row["status"], row["status"])),
        row["value"],
        row["threshold"],
        row["count"],
        _fmt_time(row["first_time"]),
        _fmt_time(row["last_time"]),
        _fmt_time(row["resolved_time"]),
        row["message"],
    ]


def iter_alert_export_rows(
    status: Any = None, item: Any = None, range_key: Any = "30d", chunk_size: Any = EXPORT_CHUNK_SIZE
) -> Any:
    """告警导出逐行生成：单条游标查询，内存不随行数增长（CSV 直接流式下发）。"""
    from ops_monitor.models import MonitorAlert

    item_labels = dict(MonitorAlert.Item.choices)
    status_labels = dict(MonitorAlert.Status.choices)
    deadline = timezone.now() - datetime.timedelta(seconds=EVENT_RANGES.get(range_key, 2592000))
    queryset = MonitorAlert.objects.filter(last_time__gte=deadline)
    if status in MonitorAlert.Status.values:
        queryset = queryset.filter(status=status)
    if item in ALERT_ITEMS:
        queryset = queryset.filter(item=item)
    values = queryset.order_by("-last_time", "-pk").values(
        "pk",
        "item",
        "status",
        "value",
        "threshold",
        "message",
        "count",
        "first_time",
        "last_time",
        "resolved_time",
    )
    for row in values.iterator(chunk_size=chunk_size):
        yield _alert_export_row(row, item_labels, status_labels)
