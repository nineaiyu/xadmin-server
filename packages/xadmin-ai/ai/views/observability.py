#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 观测端点（自 assistant.py 拆分，URL 路径 / 权限点 / 行为不变）。

含 usage（用量账本汇总：按天 / 按链路 / Top 用户 + 配额与并发占用）、
metrics（AI 调用观测：近 N 天用量 / 成功率 / 类型分布 / Top 用户）与
daily_report（首页 AI 日报卡：观测指标实时聚合 + 最近一期 LLM 摘要）。
三个 action 与 status 共用同一权限点路径正则，不新增权限点。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action

from common.core.response import API_SUCCESS_CODE, ApiResponse
from common.swagger.utils import get_default_response_schema


class AiObservabilityMixin:
    """AI 用量 / 观测 action（self 由组合它的 ViewSet 提供）。"""

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="usage")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def usage(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """AI 用量账本

        按天 / 链路 / 档案 / 模型 / Top 用户 + 成功率与延迟 + 配额与并发占用

        数据源 = AiUsageRecord（逐次记账，保留期随 MONITOR_RETENTION_DAYS 清理）；
        合计与档案 / 模型维度带成功率与延迟（均值恒给，P95 样本足够才给）；
        与 status/metrics/history/tools/daily-report 共用权限点路径正则
        （`(status|metrics|history|tools|usage|daily-report)$`），不新增权限点。
        """
        from ai.services.assistant.ai_usage import usage_summary

        days = request.query_params.get("days") or 7
        feature = str(request.query_params.get("feature") or "").strip()
        try:
            days = int(days)
        except (TypeError, ValueError):
            days = 7
        return ApiResponse(data=usage_summary(days=days, feature=feature))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="metrics")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def metrics(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """AI 调用观测

        近 N 天用量 / 成功率 / 类型分布 / Top 用户

        数据源 = OperationLog(auth_type=ai)：AI:ask（文档问答）/ AI:nl_query（NL 查数）/
        AI:action（受限动作）；权限点与 status 共用同一路径正则（`(status|metrics)$`，
        见菜单种子），不新增权限点。
        """
        from datetime import timedelta

        from django.db.models import Count
        from django.utils import timezone

        from ai.services.assistant.ai_usage import USAGE_MAX_DAYS
        from audit.contracts import OperationLog
        from identity.contracts import username_map

        try:
            days = int(request.query_params.get("days") or 30)
        except (TypeError, ValueError):
            days = 30
        # 窗口上限与用量账本端点（usage_summary）同口径
        days = max(1, min(days, USAGE_MAX_DAYS))
        since = (timezone.now() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

        base = OperationLog.objects.filter(
            auth_type=OperationLog.AuthType.AI,
            created_time__gte=since,
        )
        total = base.count()
        failed = base.exclude(status_code=API_SUCCESS_CODE).count()

        module_labels = {
            "AI:ask": _("AI document Q&A"),
            "AI:nl_query": _("AI NL query"),
            "AI:action": _("AI restricted action"),
        }
        by_module = [
            {
                "module": row["module"] or "",
                "label": module_labels.get(row["module"] or "", row["module"] or _("Unknown")),
                "count": row["count"],
            }
            for row in base.values("module").annotate(count=Count("id")).order_by("-count")
        ]
        top_rows = (
            base.exclude(object_pk__isnull=True)
            .exclude(object_pk="")
            .values("object_pk")
            .annotate(count=Count("id"))
            .order_by("-count")[:10]
        )
        name_map = username_map(row["object_pk"] for row in top_rows)
        # token 用量（成本维度）：DB 侧聚合 AI 用量账本（不再逐行解析审计 changes JSON）
        from ai.services.assistant.ai_usage import usage_tokens_since

        return ApiResponse(
            data={
                "days": days,
                "total": total,
                "success": total - failed,
                "failed": failed,
                "by_module": by_module,
                "top_users": [
                    {"username": name_map.get(row["object_pk"], row["object_pk"][:12]), "count": row["count"]}
                    for row in top_rows
                ],
                "tokens": usage_tokens_since(since),
            }
        )

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="daily-report")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def daily_report(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """AI 日报

        首页日报卡数据：观测指标实时聚合 + 最近一期 LLM 摘要（缓存，无同步
        LLM 调用）；开关 AI_DAILY_REPORT_ENABLED 默认关，关闭时仅返回
        ``enabled: false``。摘要由周期任务每日生成（ai/tasks.py），只读聚合、
        不触发任何写动作；权限点与 status 共用同一路径正则（见菜单种子）。
        """
        from ai.services.daily_report import daily_report_payload

        return ApiResponse(data=daily_report_payload())
