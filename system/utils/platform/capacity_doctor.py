#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""大表容量自检（doctor 消费）：只读读取关键日志 / 站内消息表的行数与体积。

用途：把「大表按月分区 / 归档清理」的触发阈值变成日常可见的数据。查询走
``pg_stat_user_tables``（统计收集器的估算活行数）与 ``pg_total_relation_size``，
不执行 ``COUNT(*)``，避免在大表上产生长事务与全表扫描。
"""

from collections.abc import Iterable
from typing import Any

from django.apps import apps
from django.db import connection

from system.utils.platform.report_marks import PASS, WARN

# 单表行数达到该量级即触发「分区 / 归档」评估（运维容量口径）
PARTITION_ROW_THRESHOLD = 20_000_000
# 达到该量级后需关注时间范围查询的 P95（分区评估的前置观察）
HOT_TABLE_ROW_THRESHOLD = 5_000_000

# (app_label, 模型名, 展示名)：容量跟踪面，模型缺失时自动跳过
CAPACITY_TABLES = (
    ("audit", "OperationLog", "操作日志"),
    ("audit", "UserLoginLog", "登录日志"),
    ("file", "FileAccessLog", "文件访问日志"),
    ("notifications", "MessageContent", "站内消息"),
)

_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def format_size(num_bytes: int | float | None) -> str:
    """字节数 → 人类可读（B/KB/MB/GB/TB，非字节单位保留一位小数）。"""
    value = float(num_bytes or 0)
    for unit in _SIZE_UNITS:
        if value < 1024 or unit == _SIZE_UNITS[-1]:
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def capacity_tables() -> list[tuple[str, str]]:
    """返回 [(展示名, 数据库表名)]；模型未注册时跳过该项。"""
    tables = []
    for app_label, model_name, title in CAPACITY_TABLES:
        try:
            model = apps.get_model(app_label, model_name)
        except LookupError:
            continue
        tables.append((title, model._meta.db_table))
    return tables


def collect_table_capacity(table_names: Iterable[str]) -> dict[str, dict[str, int]]:
    """PostgreSQL 只读查询：{表名: {"rows": 估算活行数, "bytes": 总占用字节}}。

    查询失败（连接异常 / 非 PostgreSQL 方言）由调用方降级处理。
    """
    names = list(table_names)
    if not names:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname,
                   GREATEST(s.n_live_tup, 0),
                   pg_total_relation_size(c.oid)
              FROM pg_class c
              JOIN pg_stat_user_tables s ON s.relid = c.oid
             WHERE c.relname = ANY(%s)
            """,
            [names],
        )
        return {row[0]: {"rows": int(row[1]), "bytes": int(row[2])} for row in cursor.fetchall()}


def capacity_findings(tables: Iterable[tuple[str, str]], stats: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    """按阈值把容量统计转成 doctor 条目（纯函数，便于单测）。"""
    findings = []
    for title, table_name in tables:
        item = stats.get(table_name)
        name = f"大表容量·{title}"
        if item is None:
            findings.append(
                {
                    "level": "warn",
                    "name": name,
                    "detail": f"未找到表 {table_name}（迁移未应用？）",
                    "fix": "python manage.py migrate",
                }
            )
            continue
        rows = item["rows"]
        detail = f"{rows:,} 行（估算）/ {format_size(item['bytes'])}，分区评估阈值 {PARTITION_ROW_THRESHOLD:,} 行"
        if rows >= PARTITION_ROW_THRESHOLD:
            findings.append(
                {
                    "level": "warn",
                    "name": name,
                    "detail": f"{detail}——已达阈值，需评估按月分区或归档清理",
                    "fix": "按容量口径评估按月分区 / 归档清理（见 docs/ops/deployment-docker.md）",
                }
            )
        elif rows >= HOT_TABLE_ROW_THRESHOLD:
            findings.append(
                {
                    "level": "pass",
                    "name": name,
                    "detail": f"{detail}；已达热表量级，关注时间范围查询 P95",
                }
            )
        else:
            findings.append({"level": "pass", "name": name, "detail": detail})
    return findings


def report_table_capacity(report: Any) -> None:
    """大表容量自检输出；非 PostgreSQL 或查询失败时降级为跳过提示。"""
    tables = capacity_tables()
    if not tables:
        report(PASS, "大表容量", "未发现需跟踪的大表模型（跳过）")
        return
    if connection.vendor != "postgresql":
        report(PASS, "大表容量", f"当前数据库为 {connection.vendor}，跳过大表容量检查")
        return
    try:
        stats = collect_table_capacity(table for _title, table in tables)
    except Exception as exc:  # noqa: BLE001 只读自检失败不应阻断 doctor 其余检查
        report(WARN, "大表容量", f"读取容量统计失败（跳过）：{exc}")
        return
    for item in capacity_findings(tables, stats):
        mark = PASS if item["level"] == "pass" else WARN
        report(mark, item["name"], item["detail"], item.get("fix"))
