#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审批流引擎的节点结算与撤回原语（自 ``engine`` 平移）：节点通过后的分策略结算、
活动节点判定与撤回主体。

对外的既有导入面（``approval.services.approval_flow.engine``）经该模块再导出保持不变。
打桩口径：结算内部推进直接解析**本模块**导入的 ``_advance`` / ``_notify``（与
``engine_nodes`` 同口径），patch ``engine._advance`` 只影响 engine 自身的直接调用。
"""

from typing import Any

from django.db.models import Count, Max, Q
from django.utils.translation import gettext_lazy as _

from approval.services.approval.display import user_display

from .conditions import resolve_assignee_pairs
from .constants import _models, return_count_reset_enabled
from .engine_events import _cancel_pending_tasks, _finish_instance, _invalidate_pending_count, _notify
from .engine_nodes import _advance


def _settle_node_after_approve(instance: Any, node: Any, branch_key: str = "") -> set[Any]:
    """节点通过后的结算（OR/RATIO/AND/SEQ 共用）：返回需要失效待办计数的 assignee pk 集合。

    人工通过（approve_task）与超时自动通过（periodic.execute_timeout_actions）共用：
    - 或签：节点即通过，其余待办作废并推进；
    - 比例会签：达标即推进；剩余可决人数不足以达标时提前驳回整单；
    - 会签：无剩余待办才推进；
    - 依次会签：为下一位候选人生成待办（未轮到的候选人不提前收到通知），
      候选人耗尽才推进——转交保留原序号，序号从既有任务行推算。
    调用方持有实例行锁；调用前本任务已完成（或签外不自动作废他人）。
    """
    ApprovalNodeTask = _models().Task
    ApprovalInstance = _models().Instance

    invalidated: set[Any] = set()
    if node.approve_type == node.ApproveType.SEQ:
        pairs = resolve_assignee_pairs(node, instance.creator, instance.form_data, instance.node_assignees)
        # 序号永远按本轮推算：退回后目标节点旧任务已标记历史轮次，不能混入 max(sequence)
        node_tasks = ApprovalNodeTask.objects.filter(instance=instance, node=node).exclude(is_history=True)
        max_sequence = node_tasks.aggregate(value=Max("sequence")).get("value")
        next_sequence = 0 if max_sequence is None else int(max_sequence) + 1
        if next_sequence < len(pairs):
            user, source = pairs[next_sequence]
            ApprovalNodeTask.objects.create(
                instance=instance,
                node=node,
                node_name=node.name,
                node_order=node.order,
                assignee=user,
                assignee_display=user_display(user),
                delegate_from=source,
                sequence=next_sequence,
                branch_key=branch_key,
            )
            _notify([user], "submitted", instance)
            _invalidate_pending_count([user])
            return invalidated
        _advance(instance, node, branch_key)
    elif node.approve_type == node.ApproveType.OR:
        # 或签：任一通过即节点通过，其余待办作废
        invalidated.update(_cancel_pending_tasks(instance, node=node))
        _advance(instance, node, branch_key)
    elif node.approve_type == node.ApproveType.RATIO:
        # 比例会签：通过数/候选总数 ≥ ratio% 即通过；已作废行（转交换人/减签移除）
        # 不计入候选总数——减签才能真正降低达标线（转交一出一进、总数不变）；
        # 剩余可决人数不足以达标时提前驳回（全员拒绝必然落入此条件）
        node_tasks = ApprovalNodeTask.objects.filter(instance=instance, node=node).exclude(
            status=ApprovalNodeTask.Status.CANCELLED
        )
        if return_count_reset_enabled():
            # 退回重审清零开关开启：只统计本轮任务行（退回时既有行已标记历史轮次）
            node_tasks = node_tasks.exclude(is_history=True)
        # 单次聚合替代三次 count：通过路径在比例会签节点上每次审批都会触发
        stats = node_tasks.aggregate(
            total=Count("pk"),
            approved=Count("pk", filter=Q(status=ApprovalNodeTask.Status.APPROVED)),
            pending=Count("pk", filter=Q(status=ApprovalNodeTask.Status.PENDING)),
        )
        total = stats["total"] or 0
        approved = stats["approved"] or 0
        pending = stats["pending"] or 0
        required = -(-total * (node.approve_ratio or 100) // 100)  # ceil
        if approved >= required:
            invalidated.update(_cancel_pending_tasks(instance, node=node))
            _advance(instance, node, branch_key)
        elif approved + pending < required:
            # 提前驳回：剩余可决人数已不足以达标。正常动作序列不产生该组合（驳回即
            # 终止整单、减签同时降低 total、转交一出一进总数不变），只有外部写库 /
            # 数据修复留下的「REJECTED 行 + 在途实例」才会落进来；保留是为了让这类
            # 脏数据收敛到终态，而不是把单永久挂在 PENDING。
            invalidated.update(_cancel_pending_tasks(instance))
            if _finish_instance(
                instance,
                ApprovalInstance.Status.REJECTED,
                str(_("Approval ratio cannot be reached, the application is rejected")),
            ):
                _notify([instance.creator], "rejected", instance)
        # 其余：等待更多审批人处理
    else:
        remaining = ApprovalNodeTask.objects.filter(
            instance=instance, node=node, status=ApprovalNodeTask.Status.PENDING
        ).exists()
        if not remaining:
            _advance(instance, node, branch_key)
    return invalidated


def _task_on_active_node(instance: Any, task: Any) -> bool:
    """任务是否位于活动节点：并行分支任务以 pending 态即视为活动（分支内节点
    没有独立的「当前节点」仓储）；非并行任务仍要求与实例 current_node 一致。"""
    if getattr(task, "branch_key", ""):
        return True
    return task.node_id is not None and instance.current_node_id == task.node_id


def _cancel_instance_locked(instance: Any, user: Any) -> Any:
    """撤回主体（调用方已进入事务：实例行锁保证并发串行化）。"""
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    # 锁实例行并在锁内重新读取：与并发的审批/驳回互斥
    instance = ApprovalInstance.objects.select_for_update().filter(pk=instance.pk).first()
    if instance is None:
        return False, str(_("The application does not exist"))
    if instance.creator_id != user.pk and not getattr(user, "is_superuser", False):
        return False, str(_("Only the applicant can cancel the application"))
    if instance.status != ApprovalInstance.Status.PENDING:
        return False, str(_("Only pending applications can be cancelled"))

    pending = list(
        ApprovalNodeTask.objects.filter(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        .select_related("assignee")
        .exclude(assignee=None)
    )
    _cancel_pending_tasks(instance)
    if _finish_instance(instance, ApprovalInstance.Status.CANCELLED):
        _notify([task.assignee for task in pending], "cancelled", instance)
    # 精确失效集：被作废待办的全体 assignee（pending 已加载，无需二次查询）
    _invalidate_pending_count({task.assignee_id for task in pending})
    return True, None
