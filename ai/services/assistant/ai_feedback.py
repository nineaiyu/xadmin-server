#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 回答反馈聚合：用量观测面板的点赞/点踩计数。"""

from typing import Any


def feedback_stats(since: Any) -> dict[str, int]:
    """窗口内全站回答反馈计数（消息创建时间口径，空反馈不计）。"""
    from django.db.models import Count

    from ai.models.ai import AiChatMessage

    rows = (
        AiChatMessage.objects.filter(created_time__gte=since)
        .exclude(feedback="")
        .values("feedback")
        .annotate(total=Count("pk"))
    )
    stats = {"up": 0, "down": 0}
    for row in rows:
        if row["feedback"] in stats:
            stats[row["feedback"]] = int(row["total"] or 0)
    return stats
