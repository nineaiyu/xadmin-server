#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审批流的退回动作：驳回即终止之外的「退回上一/指定节点重审」。

与 engine 的关系：退回**改变推进位置**（current_node 回退并重开目标节点），但复用
引擎的节点候选解析 / 任务落库 / 待办失效原语，自身不做推进（目标节点重新走完后再由
engine 的 approve → _advance 正常向前流转）。engine 不反向依赖本模块（包级
``__init__`` 统一再导出）。

版本化联动：目标节点行按实例钉住的 ``flow_version`` 解析
（``nodes_effective_at``），退回只重开「实例实际经过的那一行」，改版不影响在途单。
"""

import uuid
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from approval.services.approval.display import user_display

from .conditions import nodes_effective_at, ordered_nodes, resolve_assignee_pairs
from .constants import _models, return_count_reset_enabled
from .engine import (
    _cancel_pending_tasks,
    _emit_flow_event,
    _instance_version,
    _invalidate_pending_count,
    _notify,
)
from .parallel import order_in_parallel_span


def returnable_nodes(instance: Any) -> list[Any]:
    """可退回节点列表（实例已途经、非当前节点），按 order 降序（上一节点在前）。

    「已途经」= 存在任意状态的任务行（任务即节点被进入的事实记录）；返回
    ``[{"order", "name"}]`` 供退回弹窗选择。
    """
    ApprovalNodeTask = _models().Task
    if instance.status != _models().Instance.Status.PENDING or instance.current_node_id is None:
        return []
    if getattr(instance.current_node, "node_type", "approval") != "approval":
        # 并行区域（当前节点固定在汇聚节点 / 阻塞在网关）不支持退回
        return []

    visited = (
        ApprovalNodeTask.objects.filter(instance=instance)
        .exclude(node_order=instance.current_node.order)
        .order_by("node_order")
        .values_list("node_order", "node_name")
    )
    # 同一 order 可能有多行（或签/会签/历史往返）：按 order 去重保留最近名称
    by_order: dict[str, Any] = {}
    for order, name in visited:
        by_order[order] = name
    nodes = ordered_nodes(instance.flow, _instance_version(instance))
    return [
        {"order": order, "name": by_order[order]}
        for order in sorted(by_order, reverse=True)
        if not order_in_parallel_span(nodes, order)
    ]


def _resolve_return_target(instance: Any, user: Any, target_order: Any) -> tuple[Any, list[Any], str | None]:
    """退回的目标解析：参与者校验 → 目标节点定位 → 候选预解析（写入前 fail-closed）。

    返回 (target_node, pairs, error)；error 非空时不产生任何写入。
    """
    ApprovalNodeTask = _models().Task

    is_participant = (
        ApprovalNodeTask.objects.filter(instance=instance, node=instance.current_node)
        .filter(Q(assignee=user) | Q(actor=user))
        .exists()
    )
    if not (is_participant or getattr(user, "is_superuser", False)):
        return None, [], str(_("Only the current node approvers can return the application"))

    current_order = instance.current_node.order
    visited = set(ApprovalNodeTask.objects.filter(instance=instance).values_list("node_order", flat=True))
    if target_order in (None, ""):
        earlier = [order for order in visited if order < current_order]
        if not earlier:
            return None, [], str(_("There is no earlier node to return to"))
        target_order = max(earlier)
    try:
        target_order = int(target_order)
    except (TypeError, ValueError):
        return None, [], str(_("Operation failed. Abnormal data"))
    if target_order >= current_order:
        return None, [], str(_("The return target must be an earlier node that has been visited"))
    if target_order not in visited:
        return None, [], str(_("The return target must be an earlier node that has been visited"))

    # 版本化联动：解析实例钉住版本下的目标节点行（不存在即定义已不可达，fail-closed）
    target_node = nodes_effective_at(instance.flow, _instance_version(instance)).filter(order=target_order).first()
    if target_node is None:
        return None, [], str(_("The node has been removed, please contact the administrator"))
    if order_in_parallel_span(ordered_nodes(instance.flow, _instance_version(instance)), target_order):
        # 并行区域内的节点不可单独重开：分支完成记录无法收敛（明确拒绝并给替代路径）
        return (
            None,
            [],
            str(
                _(
                    "Nodes inside a parallel branch cannot be returned to; "
                    "return to a node before the parallel fork instead"
                )
            ),
        )

    # 目标节点候选预解析：无可用审批人时在写入前拒绝（退回不能造成卡死单）
    pairs = resolve_assignee_pairs(target_node, instance.creator, instance.form_data, instance.node_assignees)
    if not pairs:
        return (
            None,
            [],
            str(_("Node {} has no available approver. Please check the approver configuration of this node")).format(
                target_node.name
            ),
        )
    return target_node, pairs, None


@transaction.atomic  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def return_instance(instance: Any, user: Any, reason: str, target_order: Any = None, task_pk: Any = None) -> Any:
    """退回：当前节点待办作废，实例回退到已途经的目标节点重开重审。返回 (ok, detail)。

    - 权限：当前节点待办处理人本人或超管（引擎侧复核，视图侧另有可见域收敛）；
    - 目标：缺省 = 上一途经节点；显式指定必须**已途经**且 order 小于当前节点
      （不允许跳到未到达的节点，防止构造从未走过的路径）；
    - 目标节点无可用审批人时 fail-closed 拒绝（先解析候选、后落任何写入）；
    - 语义：实例保持 PENDING、current_node 回退，目标节点重新建 PENDING 任务；
      退回原因随被作废任务与通知留痕，Webhook 发 ``flow.returned``；
    - 重审计数清零开关（``APPROVAL_RETURN_RESET_COUNT``，默认关）开启时：重开
      前把实例既有任务行全部标记历史轮次，比例会签结算只统计本轮——首轮已投者
      在新轮需重新投票；关闭时历史 APPROVED 行继续混入新轮达标线计算（既有行为）。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    reason = (reason or "").strip()
    if not reason:
        return False, str(_("Return reason is required"))

    # 锁实例行并在锁内重新读取：与并发的审批/驳回/撤回互斥
    instance = ApprovalInstance.objects.select_for_update().filter(pk=instance.pk).first()
    if instance is None:
        return False, str(_("The application does not exist"))
    if instance.status != ApprovalInstance.Status.PENDING:
        return False, str(_("Only pending applications can be returned"))
    if instance.current_node_id is None or instance.current_node is None:
        return False, str(_("The application has no active node"))
    if getattr(instance.current_node, "node_type", "approval") != "approval":
        return False, str(_("Return is not supported while the application is in parallel branches"))

    if task_pk:
        # task_pk 用于精确校验被退回的待办：必须属于本实例且位于当前节点。
        # 主键形态先在引擎入口归一：非法串直接进 filter 会在查询集求值时抛
        # Django ValidationError（DRF 处理器覆盖不到 → 500），与视图侧同口径
        # 按「任务不存在」拒绝，畸形值不送进 ORM。
        try:
            task_pk = uuid.UUID(str(task_pk))
        except (AttributeError, TypeError, ValueError):
            return False, str(_("The task does not exist"))
        source_task = ApprovalNodeTask.objects.filter(pk=task_pk, instance=instance).first()
        if source_task is None:
            return False, str(_("The task does not exist"))
        if source_task.node_id != instance.current_node_id:
            return False, str(_("The task is not in the current node"))

    target_node, pairs, error = _resolve_return_target(instance, user, target_order)
    if error:
        return False, error

    now = timezone.now()
    return_note = str(_("Returned to node {}: {}")).format(target_node.name, reason[:180])
    # 处理人自己的任务带退回原因（其余当前节点待办由 _cancel_pending_tasks 统一作废）
    mine = (
        ApprovalNodeTask.objects.filter(instance=instance, node=instance.current_node)
        .filter(Q(assignee=user) | Q(actor=user))
        .first()
    )
    if mine is not None:
        ApprovalNodeTask.objects.filter(pk=mine.pk, status=ApprovalNodeTask.Status.PENDING).update(
            status=ApprovalNodeTask.Status.CANCELLED,
            actor=user,
            actor_display=user_display(user),
            comment=return_note[:255],
            acted_at=now,
            updated_time=now,
        )

    invalidated = set(_cancel_pending_tasks(instance))
    invalidated.add(user.pk)
    if target_node.approve_type == target_node.ApproveType.SEQ:
        # 依次会签的序号推算必须按「本轮」重新开始，否则退回后首位候选人通过会
        # 沿用上一轮的最大序号，直接跳过本轮其余候选人。仅对 SEQ 标记轮次：
        # 会签/比例按既有口径（计数清零开关控制历史行是否混入达标线）。
        ApprovalNodeTask.objects.filter(instance=instance, node=target_node).update(is_history=True)
    if return_count_reset_enabled():
        # 重审计数清零：实例既有任务行全部标记为历史轮次——比例会签结算与节点
        # 进度只统计本轮（随后新建的 PENDING 行），首轮已投者在新轮需重新投票。
        # 全实例打标（而非仅目标节点）：退回后的重推进会经其他节点，其历史行
        # 同样不得混入新轮结算；已 True 的行重复置位幂等。
        ApprovalNodeTask.objects.filter(instance=instance).update(is_history=True)
    # 依次会签节点只重开第一位候选人，其余候选人由通过动作逐个派发
    create_pairs = pairs[:1] if target_node.approve_type == target_node.ApproveType.SEQ else pairs
    candidates = [user_ for user_, _source in create_pairs]
    for candidate, source in create_pairs:
        ApprovalNodeTask.objects.create(
            instance=instance,
            node=target_node,
            node_name=target_node.name,
            node_order=target_node.order,
            assignee=candidate,
            assignee_display=user_display(candidate),
            # 保留委托来源：时间线才能标注「由 X 代理」
            delegate_from=source,
            sequence=0,
        )
    ApprovalInstance.objects.filter(pk=instance.pk).update(current_node=target_node, updated_time=now)
    instance.current_node = target_node
    _notify(candidates, "returned", instance, extra=reason[:200])
    _notify([instance.creator], "returned", instance, extra=reason[:200])
    _invalidate_pending_count(invalidated | {candidate.pk for candidate in candidates})
    _emit_flow_event("flow.returned", instance)
    return True, None
