#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""定时报表投递计划：下次投递时刻计算与配置快照。

与 ``dataset.analysis_tasks`` 的分发判定互补：分发按「最近一次应当执行的时刻是否
已过」判定到期，本模块算的是「下一次应当执行的时刻」，供管理端预览投递计划
（配置是否正确、下次什么时候发、投给谁）——不再只能靠等一期投递来验证。

``cron_expression`` 优先于 frequency/send_time 三档（与分发口径一致）；配置不可解析
（非法 cron / send_time）时 ``valid=False`` 且不给出下次时刻，让「配错了」可见。
"""

from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone

#: 与分发侧同口径的三档频次（其余取值按 daily 处理，与 Report.Frequency 默认一致）
FREQUENCY_VALUES = ("daily", "weekly", "monthly")


def _local_now(now: Any = None) -> Any:
    return now or timezone.localtime()


def parse_send_time(value: Any) -> tuple[int, int] | None:
    """HH:MM → (hour, minute)：格式异常返回 None（fail-closed，不给下次时刻）。"""
    try:
        raw_hour, raw_minute = str(value or "").split(":", 1)
        hour, minute = int(raw_hour), int(raw_minute)
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def next_cron_hit(expression: Any, now: Any = None) -> Any:
    """cron 表达式在 now 之后的最近命中时刻：非法表达式返回 None。"""
    from croniter import croniter

    text = str(expression or "").strip()
    if not croniter.is_valid(text):
        return None
    moment = _local_now(now).replace(second=0, microsecond=0)
    return croniter(text, moment).get_next(datetime)


def next_three_tier_hit(report: Any, now: Any = None) -> Any:
    """daily / weekly / monthly 的下一次到期时刻（send_time 非法返回 None）。"""
    parsed = parse_send_time(getattr(report, "send_time", ""))
    if parsed is None:
        return None
    current = _local_now(now).replace(second=0, microsecond=0)
    today_at = current.replace(hour=parsed[0], minute=parsed[1])
    frequency = str(getattr(report, "frequency", "") or "daily")
    if frequency == "weekly":
        weekday = int(getattr(report, "weekday", 0) or 0)
        candidate = today_at + timedelta(days=(weekday - current.weekday()) % 7)
        # 恰好在命中分钟时给「下一周」：预览口径是严格未来（本期要么已发、要么被补跑）
        return candidate if candidate > current else candidate + timedelta(days=7)
    if frequency == "monthly":
        # month_day 钳到 28：任意月份都合法，无月末歧义（与分发侧一致）
        month_day = min(max(int(getattr(report, "month_day", 1) or 1), 1), 28)
        candidate = today_at.replace(day=month_day)
        if candidate > current:
            return candidate
        year, month = current.year, current.month + 1
        if month > 12:
            year, month = year + 1, 1
        return candidate.replace(year=year, month=month, day=month_day)
    return today_at if today_at > current else today_at + timedelta(days=1)


def next_due_at(report: Any, now: Any = None) -> Any:
    """下一次应投递时刻：cron 优先，否则取三档；不可解析返回 None。"""
    expression = str(getattr(report, "cron_expression", "") or "").strip()
    if expression:
        return next_cron_hit(expression, now)
    return next_three_tier_hit(report, now)


def _iso(value: Any) -> str:
    return value.isoformat() if value else ""


def schedule_snapshot(report: Any, now: Any = None) -> dict[str, Any]:
    """投递计划快照：调度配置 + 下次投递时刻 + 最近一次结果 + 投递对象。

    ``channels`` 走 ``report_notify_channels``（空 = 仅邮件）与执行侧同源，
    避免预览页与实际投递渠道两套口径。
    """
    from dataset.report_render import report_notify_channels

    expression = str(getattr(report, "cron_expression", "") or "").strip()
    next_run = next_due_at(report, now)
    return {
        "mode": "cron" if expression else "frequency",
        "cron_expression": expression,
        "frequency": str(getattr(report, "frequency", "") or ""),
        "send_time": str(getattr(report, "send_time", "") or ""),
        "weekday": int(getattr(report, "weekday", 0) or 0),
        "month_day": int(getattr(report, "month_day", 1) or 1),
        "is_active": bool(getattr(report, "is_active", False)),
        # 配置可解析性：false 时前端应提示「调度不可解析，不会投递」
        "valid": next_run is not None,
        "next_run_at": _iso(next_run),
        "last_run_at": _iso(getattr(report, "last_run_at", None)),
        "last_status": str(getattr(report, "last_status", "") or ""),
        "channels": list(report_notify_channels(report)),
        "recipients_count": len(getattr(report, "recipients", None) or []),
        "im_recipients_count": len(getattr(report, "im_recipients", None) or []),
    }
