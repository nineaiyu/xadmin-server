#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""定时报表派发侧：到期判定 + 派发占位 + 任务派发（自 analysis_tasks 拆分，行为不变）。

- 到期判定 = 「最近一次应当执行的时刻」晚于「上次执行时刻（首次执行前取建单时刻）」，
  因此 beat 延迟 / worker 停机 / 任务积压时会在恢复后补跑漏掉的期次；执行与分发解耦
  （长渲染不阻塞扫描）；
- ``cron_expression`` 优先于 frequency × send_time(× weekday) 三档；配置不可解析时
  fail-closed（返回 None = 不到期），不误发；
- 派发占位把「判定到期 + 派发」收敛为一次原子操作：beat 每分钟扫描，而 ``last_run_at``
  只有任务完成后才推进，worker 停机 / 积压恢复的瞬间多条扫描会并发看到同一期次；
- 派发前预创建 ExportRecord（pk == celery task_id 契约），broker 拒收时回滚占位与记录。

模块间分工：celery 任务入口与执行体留在 ``dataset.analysis_tasks``（任务名 / beat
注册名随之不变），本模块只承载可独立测试的判定、占位与派发辅助。
"""

from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone


def report_due(report: Any, now: Any = None) -> bool:
    """到期判定：cron_expression 优先；否则 frequency × send_time(× weekday)。now 仅供测试注入。

    判定口径是「最近一次应当执行的时刻」晚于「上次执行时刻（首次执行前取建单时刻）」，
    而不是「当前分钟正好等于 send_time」——后者在 beat 延迟 / worker 停机 / 任务积压时
    错过命中分钟就整期漏发（daily 要再等一天），且要求分钟必须精确相等。
    """
    now = now or timezone.localtime()
    due_at = last_due_at(report, now)
    if due_at is None:
        return False
    reference = getattr(report, "last_run_at", None) or getattr(report, "created_time", None)
    if reference is None:
        # 无参考点（未落库的裸对象）：视为到期，交由调用方判定
        return True
    within_window: bool = reference < due_at
    return within_window


def last_due_at(report: Any, now: Any = None) -> Any:
    """最近一次「应当执行」的时刻（无则 None）：cron 取上一个命中时刻，三档取到期点。"""
    now = now or timezone.localtime()
    expression = (getattr(report, "cron_expression", "") or "").strip()
    if expression:
        return _last_cron_hit(expression, now)
    return _three_tier_due_at(report, now)


def _last_cron_hit(expression: str, now: Any = None) -> Any:
    """cron 表达式在 now 之前（含当分钟）的最近命中时刻：非法表达式返回 None（fail-closed）。"""
    from croniter import croniter

    expression = (expression or "").strip()
    if not croniter.is_valid(expression):
        return None
    now = now or timezone.localtime()
    moment = now.replace(second=0, microsecond=0)
    if croniter.match(expression, moment):
        return moment
    return croniter(expression, moment).get_prev(datetime)


def _parse_send_time(value: str) -> Any:
    """HH:MM → (hour, minute)：格式异常返回 None（fail-closed，不误发）。"""
    try:
        raw_hour, raw_minute = str(value or "").split(":", 1)
        hour, minute = int(raw_hour), int(raw_minute)
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def _three_tier_due_at(report: Any, now: Any = None) -> Any:
    """daily / weekly / monthly 的最近一次到期时刻（send_time 非法返回 None）。"""
    now = now or timezone.localtime()
    parsed = _parse_send_time(getattr(report, "send_time", ""))
    if parsed is None:
        return None
    now = now.replace(second=0, microsecond=0)
    today_at = now.replace(hour=parsed[0], minute=parsed[1])
    frequency = str(getattr(report, "frequency", "") or "")
    if frequency == "daily":
        return today_at if today_at <= now else today_at - timedelta(days=1)
    if frequency == "weekly":
        weekday = int(getattr(report, "weekday", 0) or 0)
        candidate = today_at - timedelta(days=(now.weekday() - weekday) % 7)
        if candidate > now:
            candidate -= timedelta(days=7)
        return candidate
    if frequency == "monthly":
        # month_day（1~28，序列化器保证范围）：取「最近一次已过的每月 month_day 时刻」；
        # 钳到 28 后任意月份的 replace(day=month_day) 都合法，无月末歧义
        month_day = min(max(int(getattr(report, "month_day", 1) or 1), 1), 28)
        first_of_month = today_at.replace(day=1)
        candidate = first_of_month.replace(day=month_day)
        if candidate <= now:
            return candidate
        return (first_of_month - timedelta(days=1)).replace(day=month_day)
    return None


def _precreate_record(report: Any, creator: Any = None) -> str:
    """预创建 ExportRecord（下载中心条目），pk 即派发的 celery task_id。

    params 记 ``report_id``：任务中心「重跑」按记录即可重放同一报表。
    ``creator`` 缺省为报表创建者；手动重跑由操作者传入，避免他人重跑产生的
    记录出现在原作者下载中心。
    """
    from task.contracts import ExportRecord

    record = ExportRecord.objects.create(
        name=f"{report.name}-{timezone.localtime():%Y%m%d%H%M%S}",
        module="Report",
        file_format="xlsx",
        params={"report_id": str(report.pk)},
        creator=creator or report.creator,
    )
    return str(record.pk)


#: 派发占位 TTL（秒）：覆盖单次渲染的硬超时（CELERY_TASK_TIME_LIMIT = 30 分钟）加余量。
#: 任务结束（成功 / 失败 / 取消）即时释放；worker 崩溃或消息丢失时靠 TTL 自愈。
REPORT_DISPATCH_CLAIM_TTL = 30 * 60 + 120


def report_dispatch_claim_key(report_pk: Any) -> str:
    """定时报表派发占位键：同一报表同一时刻只允许一个派发者。"""
    return f"report_schedule_dispatch_claim_{report_pk}"


def claim_report_dispatch(report_pk: Any) -> bool:
    """原子占位一次派发：``cache.add`` 单命令语义，并发扫描只有一个赢者。

    beat 每分钟扫描，而 ``last_run_at`` 只有任务完成后才推进——worker 停机 / 积压后
    恢复的瞬间，多条积压扫描会并发看到同一期次（实测 3 条并发扫描产生 3 份相同报表）。
    占位把「判定到期 + 派发」收敛为一次原子操作，落选者直接跳过本轮。
    """
    from django.core.cache import cache

    return bool(cache.add(report_dispatch_claim_key(report_pk), "1", REPORT_DISPATCH_CLAIM_TTL))


def release_report_dispatch(report_pk: Any) -> None:
    """释放派发占位（任务终态调用；未持有时为空操作）。"""
    from django.core.cache import cache

    cache.delete(report_dispatch_claim_key(report_pk))


def _dispatch_report(report: Any) -> bool:
    """派发单个报表：先占位再预创建记录；broker 拒收时回滚占位与记录，避免吞掉下一期。"""
    # 执行任务定义留在 dataset.analysis_tasks（celery 任务名 / beat 注册名不变），
    # 惰性 import 同时避开模块级循环依赖
    from dataset.analysis_tasks import run_scheduled_report
    from task.contracts import ExportRecord

    if not claim_report_dispatch(report.pk):
        return False
    task_id = None
    try:
        task_id = _precreate_record(report)
        run_scheduled_report.apply_async(kwargs={"report_id": str(report.pk), "dispatch_claim": True}, task_id=task_id)
    except Exception as exc:  # noqa: BLE001 派发失败须落失败态并释放抢占后才抛出
        if task_id:
            ExportRecord.objects.filter(pk=task_id).update(
                status=ExportRecord.Status.FAILURE, error=str(exc)[:2000], updated_time=timezone.now()
            )
        release_report_dispatch(report.pk)
        raise
    return True


__all__ = [
    "REPORT_DISPATCH_CLAIM_TTL",
    "claim_report_dispatch",
    "last_due_at",
    "release_report_dispatch",
    "report_dispatch_claim_key",
    "report_due",
]
