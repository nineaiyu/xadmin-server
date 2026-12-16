#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全量审批流引擎：待办/可见域/统计查询口径。"""

import datetime
from typing import Any

from django.db.models import Count, Q
from django.utils import timezone

from .constants import FLOW_PENDING_COUNT_CACHE_SECONDS, FLOW_STATS_WINDOW_DAYS, _models, return_count_reset_enabled


def pending_tasks_for(user: Any) -> Any:
    """待我审批的任务（PENDING、指派给我、且非本人发起）。"""
    ApprovalNodeTask = _models().Task

    return ApprovalNodeTask.objects.filter(status=ApprovalNodeTask.Status.PENDING, assignee=user).exclude(
        instance__creator=user
    )


def done_tasks_for(user: Any) -> Any:
    """我处理过的任务（actor=我），与「已办」页签同口径。"""
    ApprovalNodeTask = _models().Task

    return ApprovalNodeTask.objects.filter(actor=user)


def visible_instances_for(user: Any) -> Any:
    """实例可见域：超管全部；其余「我发起 ∪ 待我审批 ∪ 我参与过 ∪ 我被抄送」。"""
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    if user.is_superuser:
        return ApprovalInstance.objects.all()
    involved = ApprovalNodeTask.objects.filter(Q(assignee=user) | Q(actor=user)).values_list("instance_id", flat=True)
    # 抄送人可见：抄送 = 知会与参与讨论（只读查看 + 评论）
    return ApprovalInstance.objects.filter(Q(creator=user) | Q(pk__in=involved) | Q(cc_users=user)).distinct()


def pending_count_for(user: Any) -> int:
    """待我审批数（10s 短缓存；与「待办」页签同口径）。"""
    from django.core.cache import cache

    if not (user and getattr(user, "is_authenticated", False)):
        return 0

    def _load() -> Any:
        return pending_tasks_for(user).count()

    count: int = cache.get_or_set(f"approval_flow_pending_count_{user.pk}", _load, FLOW_PENDING_COUNT_CACHE_SECONDS)
    return count


def node_progress_for(instance: Any, node: Any = None, tasks: Any = None) -> dict[str, Any] | None:
    """当前（或指定）节点进度：比例会签的「达标线预览」，会签/或签也给可视化数字。

    返回 ``{approve_type, approve_ratio, total, approved, pending, rejected, required, reached}``：
    - ``total``：节点**有效**候选任务数——已作废行（转交换人 / 减签移除）不计入，
      与 engine 的比例会签判定同口径（减签即时降低达标线）；退回重审清零开关
      （``APPROVAL_RETURN_RESET_COUNT``）开启时历史轮次行亦不计入；
    - ``required``：达标所需通过数——RATIO = ceil(total × ratio / 100)（与 engine 判定同源），
      AND = total，OR = 1；
    - 非审批中实例或节点无任务 → None（前端不渲染进度块）。

    ``tasks`` 可传入已预取的任务列表（序列化器路径复用 prefetch，避免列表页 N+1）。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    node = node or instance.current_node
    if instance.status != ApprovalInstance.Status.PENDING or node is None:
        return None
    if tasks is None:
        tasks = list(ApprovalNodeTask.objects.filter(instance=instance, node=node))
    else:
        tasks = [task for task in tasks if task.node_id == node.pk]
    # 与 engine 比例会签判定同口径：已作废行（转交换人/减签移除）不计入候选总数
    tasks = [task for task in tasks if task.status != ApprovalNodeTask.Status.CANCELLED]
    if return_count_reset_enabled() or node.approve_type == node.ApproveType.SEQ:
        # 退回重审清零开关开启：历史轮次行不计入（与 engine 结算同口径，
        # 否则前端进度条与实际达标线不一致）；依次会签的序号按轮次推进，
        # 历史行同样不得混入本轮进度（否则退回后进度直接显示已达标）
        tasks = [task for task in tasks if not task.is_history]
    total = len(tasks)
    approve_type = node.approve_type
    if approve_type == node.ApproveType.SEQ:
        # 依次会签：未轮到的候选人不落任务行，总数按当前定义解析为准（解析失败回退任务数）
        try:
            from .conditions import resolve_assignee_pairs

            candidate_total = len(
                resolve_assignee_pairs(node, instance.creator, instance.form_data, instance.node_assignees)
            )
        except Exception:  # noqa: BLE001 进度展示失败回退任务行口径，不阻断详情
            candidate_total = 0
        total = max(total, candidate_total)
    if not total:
        return None
    approved = sum(1 for task in tasks if task.status == ApprovalNodeTask.Status.APPROVED)
    pending = sum(1 for task in tasks if task.status == ApprovalNodeTask.Status.PENDING)
    rejected = sum(1 for task in tasks if task.status == ApprovalNodeTask.Status.REJECTED)
    if approve_type == node.ApproveType.RATIO:
        required = -(-total * (node.approve_ratio or 100) // 100)  # ceil，与 engine 同口径
    elif approve_type == node.ApproveType.OR:
        required = 1
    else:
        required = total
    return {
        "approve_type": approve_type,
        "approve_ratio": node.approve_ratio or 100,
        "total": total,
        "approved": approved,
        "pending": pending,
        "rejected": rejected,
        "required": required,
        "reached": approved >= required,
    }


def instance_stats(user: Any, days: int = FLOW_STATS_WINDOW_DAYS) -> dict[str, Any]:
    """流程审批统计（近 N 天）：我提交 / 我通过 / 我驳回 / 我的待办。

    「我通过 / 我驳回」由一条条件聚合（``Count(filter=...)``）产出，替代逐状态各一条 COUNT。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    since = timezone.now() - datetime.timedelta(days=days)
    window = ApprovalInstance.objects.filter(created_time__gte=since)
    acted = ApprovalNodeTask.objects.filter(acted_at__gte=since, actor=user)
    acted_counts = acted.aggregate(
        approved=Count("pk", filter=Q(status=ApprovalNodeTask.Status.APPROVED)),
        rejected=Count("pk", filter=Q(status=ApprovalNodeTask.Status.REJECTED)),
    )
    return {
        "days": days,
        "submitted": window.filter(creator=user).count(),
        "approved": acted_counts["approved"],
        "rejected": acted_counts["rejected"],
        "pending": pending_count_for(user),
    }
