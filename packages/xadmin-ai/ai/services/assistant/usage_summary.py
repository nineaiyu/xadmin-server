#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 用量汇总口径（自 ``ai_usage`` 拆出）：按天 / 链路 / 双轨 / 档案 / 模型 / Top 用户聚合。

只读聚合，不写账本：分组与延迟分位数（``percentile_disc``）都在数据库侧完成——
365 天窗口下调用量可达数百万行，把明细读进内存是明显的 CPU 与内存热点。
``by_profile`` / ``by_model`` 的「键为空不入表」与「均值恒给、P95 样本足够才给」口径
见 ``_group_dimension`` / ``_latency_fields``。
"""

import datetime
from typing import Any

from django.db.models import Aggregate, Avg, Count, IntegerField, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from ai.services.assistant.ai_quota import quota_limits
from ai.services.assistant.ai_stream_slots import stream_slots_in_use

# 用量/观测端点查询窗口的天数上限（usage 与 metrics 共用同一口径）
USAGE_MAX_DAYS = 365
# p95 延迟的最小样本量：低于此值只给均值（小样本分位数不可靠，给均值会被误读为长尾正常）
P95_MIN_SAMPLES = 20


class _PercentileDisc95(Aggregate):
    """数据库侧最近秩 P95（``percentile_disc``），避免把窗口内全部耗时读进内存。"""

    function = "PERCENTILE_DISC"
    template = "%(function)s(0.95) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = IntegerField()


def _latency_fields(avg: Any, p95: Any, samples: Any) -> dict[str, Any]:
    """延迟统计（毫秒）：均值恒给，p95 仅在样本量足够时给（小样本给均值会掩盖长尾）。"""
    sample_count = int(samples or 0)
    if not sample_count:
        return {"avg_latency_ms": None, "p95_latency_ms": None, "latency_samples": 0}
    return {
        "avg_latency_ms": round(float(avg or 0), 1),
        "p95_latency_ms": int(p95) if sample_count >= P95_MIN_SAMPLES and p95 is not None else None,
        "latency_samples": sample_count,
    }


def _group_dimension(rows: Any, key: str) -> list[dict[str, Any]]:
    """按维度键（档案 / 模型）聚合：调用 / 失败 / token / 成功率 / 延迟；键为空不入表。

    分组与延迟分位数都在数据库侧完成（``percentile_disc``），不再把窗口内
    全部明细读进内存——365 天窗口下调用量可达数百万行。
    """
    groups = (
        rows.exclude(**{key: ""})
        .values(key)
        .annotate(
            calls=Count("pk"),
            failed=Count("pk", filter=Q(ok=False)),
            tokens=Sum("tokens_total"),
            avg_latency=Avg("duration_ms"),
            p95_latency=_PercentileDisc95("duration_ms"),
        )
        .order_by("-calls")
    )
    results = []
    for row in groups:
        name = str(row.get(key) or "").strip()
        if not name:
            continue
        calls = int(row["calls"] or 0)
        failed = int(row["failed"] or 0)
        results.append(
            {
                key: name,
                "calls": calls,
                "failed": failed,
                "tokens": int(row["tokens"] or 0),
                "success_rate": round((1 - failed / max(calls, 1)) * 100, 1),
                **_latency_fields(row["avg_latency"], row["p95_latency"], calls),
            }
        )
    return results


def usage_summary(days: int = 7, feature: str = "") -> dict[str, Any]:
    """用量汇总（端点用）：按天 / 按链路 / 按档案 / 按模型 / Top 用户 + 合计（含成功率与延迟）。"""
    from ai.models.ai import AiUsageRecord

    days = max(1, min(int(days or 7), USAGE_MAX_DAYS))
    since = timezone.now() - datetime.timedelta(days=days)
    rows = AiUsageRecord.objects.filter(created_time__gte=since)
    if feature:
        rows = rows.filter(feature=feature)
    totals = rows.aggregate(
        calls=Count("pk"),
        tokens=Sum("tokens_total"),
        failed=Count("pk", filter=Q(ok=False)),
        avg_latency=Avg("duration_ms"),
        p95_latency=_PercentileDisc95("duration_ms"),
    )
    by_day = list(
        rows.annotate(day=TruncDate("created_time"))
        .values("day")
        .annotate(calls=Count("pk"), tokens=Sum("tokens_total"))
        .order_by("day")
    )
    by_feature = list(rows.values("feature").annotate(calls=Count("pk"), tokens=Sum("tokens_total")).order_by("-calls"))
    # 双轨对照：仅动作草稿链路带轨道标记（native / prompt），其余为空不在本表出现
    by_track = list(
        rows.exclude(track="")
        .values("track")
        .annotate(calls=Count("pk"), failed=Count("pk", filter=Q(ok=False)), tokens=Sum("tokens_total"))
        .order_by("-calls")
    )
    top_users = list(
        rows.exclude(creator__isnull=True)
        .values("creator__username")
        .annotate(calls=Count("pk"), tokens=Sum("tokens_total"))
        .order_by("-tokens")[:10]
    )
    # 回答反馈（点赞/点踩）：问答质量观测——消息时间的窗口内全站计数
    from ai.services.assistant.ai_feedback import feedback_stats

    # 维度明细（档案 / 模型）与延迟统计：分组与分位数均在 DB 侧完成
    total_calls = int(totals["calls"] or 0)
    failed_calls = int(totals["failed"] or 0)
    return {
        "days": days,
        "total_calls": total_calls,
        "total_tokens": int(totals["tokens"] or 0),
        "failed": failed_calls,
        "success": total_calls - failed_calls,
        "success_rate": round((1 - failed_calls / total_calls) * 100, 1) if total_calls else 0.0,
        **_latency_fields(totals["avg_latency"], totals["p95_latency"], total_calls),
        "feedback": feedback_stats(since),
        "by_day": [
            {
                "day": row["day"].isoformat() if hasattr(row["day"], "isoformat") else str(row["day"]),
                "calls": int(row["calls"] or 0),
                "tokens": int(row["tokens"] or 0),
            }
            for row in by_day
        ],
        "by_feature": [
            {"feature": row["feature"], "calls": int(row["calls"] or 0), "tokens": int(row["tokens"] or 0)}
            for row in by_feature
        ],
        "by_track": [
            {
                "track": row["track"],
                "calls": int(row["calls"] or 0),
                "failed": int(row["failed"] or 0),
                "tokens": int(row["tokens"] or 0),
                "success_rate": round(
                    (1 - int(row["failed"] or 0) / max(int(row["calls"] or 0), 1)) * 100,
                    1,
                ),
            }
            for row in by_track
        ],
        "top_users": [
            {
                "username": row["creator__username"] or "",
                "calls": int(row["calls"] or 0),
                "tokens": int(row["tokens"] or 0),
            }
            for row in top_users
        ],
        # 按档案 / 按模型分布：成功率 + 平均 / P95 延迟（键为空的行不入表，见 _group_dimension）
        "by_profile": _group_dimension(rows, "profile_name"),
        "by_model": _group_dimension(rows, "model"),
        "quota": quota_limits(),
        "stream_slots": stream_slots_in_use(),
    }
