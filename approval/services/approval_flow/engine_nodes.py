#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审批流引擎的节点推进原语（自 engine.py 平移）：进入节点、并行网关展开与汇聚、
当前节点定位、下一节点推进。

对外的既有导入面（approval.services.approval_flow.engine）经该模块再导出保持不变。
打桩口径：fork 展开 / 分支汇聚直接解析**本模块**的 ``_enter_node`` / ``_advance``，
要覆盖并行分支内部路径请 patch 本模块；patch ``engine._enter_node`` 只影响 engine
内 ``create_instance`` 的首次进入。
"""

from typing import Any

from django.utils import timezone

from approval.services.approval.display import user_display
from common.utils import get_logger

from .conditions import next_node, ordered_nodes, resolve_assignee_pairs
from .constants import _models
from .engine_events import _alert_no_approver, _finish_instance, _invalidate_pending_count, _notify
from .parallel import (
    branch_key_for,
    fork_plan_of,
    matched_branch_indexes,
    next_in_branch,
    plan_forks,
)

logger = get_logger(__name__)


def _enter_node(instance: Any, node: Any, branch_key: str = "") -> bool:
    """进入节点：解析候选并建 PENDING 任务 + 通知；无候选返回 False（调用方阻塞节点）。

    运行期无候选（如角色成员被移除、部门 leader 被清空）不能自动通过：审批控制
    必须 fail-closed。此处不写 APPROVED 空任务、不推进实例，仅告警管理员；调用方
    把实例 current_node 固定到该节点并保持 PENDING，等待管理员修复配置/加签或撤回。
    委托代审的候选会记录 delegate_from（原审批人），供审批轨迹标注「由 X 代理」。

    - 依次会签（SEQ）：只为第一位候选人落待办，后续候选人由前一人通过时逐个产生；
    - 并行分支：tasks 携带 branch_key，分支完成由 _complete_branch 汇总到汇聚节点；
    - fork/join 不产生待办：fork 展开全部分支，join 只是路径标记。
    """
    ApprovalNodeTask = _models().Task
    node_type = getattr(node, "node_type", "approval")
    if node_type == "fork":
        return _start_fork(instance, node)
    if node_type == "join":
        # 汇聚节点由分支完成逻辑驱动，直接进入只发生在历史脏数据：视为通过
        return True
    pairs = resolve_assignee_pairs(node, instance.creator, instance.form_data, instance.node_assignees)
    if not pairs:
        logger.warning("approval flow node blocked (no candidate). instance:%s node:%s", instance.pk, node.pk)
        _alert_no_approver(instance, node)
        return False

    if node.approve_type == node.ApproveType.SEQ:
        user, source = pairs[0]
        ApprovalNodeTask.objects.create(
            instance=instance,
            node=node,
            node_name=node.name,
            node_order=node.order,
            assignee=user,
            assignee_display=user_display(user),
            delegate_from=source,
            sequence=0,
            branch_key=branch_key,
        )
        _notify([user], "submitted", instance)
        _invalidate_pending_count([user])
        return True

    candidates = [user for user, _source in pairs]
    ApprovalNodeTask.objects.bulk_create(
        [
            ApprovalNodeTask(
                instance=instance,
                node=node,
                node_name=node.name,
                node_order=node.order,
                assignee=user,
                # 处理人显示名快照（用户删除/改名后轨迹仍可读）
                assignee_display=user_display(user),
                delegate_from=source,
                branch_key=branch_key,
            )
            for user, source in pairs
        ]
    )
    _notify(candidates, "submitted", instance)
    _invalidate_pending_count(candidates)
    return True


def _set_current(instance: Any, node: Any) -> None:
    """更新实例当前节点（行内 UPDATE + 内存同步，调用方持有实例行锁）。"""
    _models().Instance.objects.filter(pk=instance.pk).update(current_node=node, updated_time=timezone.now())
    instance.current_node = node


def _start_fork(instance: Any, fork_node: Any) -> bool:
    """进入并行网关：记录分支进度并展开全部命中分支。

    并行期间实例 ``current_node`` 固定在汇聚节点（展示「正在并行审批」，任务归属性
    由任务行的 branch_key 判定）；全部分支完成后从汇聚节点继续推进。任一分支
    首节点无候选时该分支保持阻塞（告警），不阻断其余分支——汇聚会等待人工修复。
    """
    nodes = ordered_nodes(instance.flow, _instance_version(instance))
    plan = plan_forks(nodes).get(int(fork_node.order))
    if plan is None:
        logger.warning("approval flow fork plan invalid. instance:%s fork:%s", instance.pk, fork_node.pk)
        _alert_no_approver(instance, fork_node)
        return False
    indexes = matched_branch_indexes(fork_node, instance.form_data, plan)
    if not indexes:
        logger.warning("approval flow fork matched no branch. instance:%s fork:%s", instance.pk, fork_node.pk)
        _alert_no_approver(instance, fork_node)
        return False

    state = dict(instance.branch_state or {})
    state[str(int(fork_node.order))] = {"total": len(indexes), "done": []}
    instance.branch_state = state
    _models().Instance.objects.filter(pk=instance.pk).update(branch_state=state, updated_time=timezone.now())
    _set_current(instance, plan["join"])

    by_order = {int(node.order): node for node in nodes}
    entered = False
    for index in indexes:
        branch = plan["branches"][index]
        target = by_order.get(int(branch["start"]))
        if target is None:
            continue
        if _enter_node(instance, target, branch_key=branch_key_for(fork_node.order, index)):
            entered = True
    return entered


def _complete_branch(instance: Any, branch_key: str) -> None:
    """分支完成：记录完成标记；全部分支完成后从汇聚节点继续推进。"""
    nodes = ordered_nodes(instance.flow, _instance_version(instance))
    fork, plan, route_index = fork_plan_of(nodes, branch_key)
    if plan is None or fork is None:
        logger.warning("approval flow branch invalid. instance:%s branch:%s", instance.pk, branch_key)
        return
    state = dict(instance.branch_state or {})
    entry = dict(state.get(str(int(fork.order))) or {})
    done = list(entry.get("done") or [])
    if branch_key not in done:
        done.append(branch_key)
    entry["done"] = done
    entry.setdefault("total", len(plan["branches"]))
    state[str(int(fork.order))] = entry
    instance.branch_state = state
    _models().Instance.objects.filter(pk=instance.pk).update(branch_state=state, updated_time=timezone.now())
    if len(done) >= int(entry["total"]):
        _advance(instance, plan["join"])


def _instance_version(instance: Any) -> Any:
    """实例钉住的定义版本：推进按该版本取节点集；空/0 回退当前生效定义。

    改造前的老实例理论上都有 flow_version（发起时写入），这里兜底手工造的历史行。
    """
    version = getattr(instance, "flow_version", None)
    return version if version and version > 0 else None


def _advance(instance: Any, node: Any, branch_key: str = "") -> None:
    """节点完成后推进：下一条件命中节点 / 分支完成 / 实例通过。

    并发安全：调用方（approve_task 等）持有实例行锁（select_for_update）时同一实例
    的推进会串行化；终态跃迁另有 CAS 兜底（见 _finish_instance）。

    节点集一次取数后整段复用（推进每步在内存中求下一节点，不逐步查库）。
    ``branch_key`` 非空表示当前在并行分支内推进：分支内线性走（不支持分支内
    排他路由），走到分支边界即登记完成并等待汇聚；顶层推进遇到并行网关时展开
    分支，遇到汇聚节点（历史脏数据）直接越过。
    """
    ApprovalInstance = _models().Instance

    version = _instance_version(instance)
    nodes = ordered_nodes(instance.flow, version)
    if branch_key:
        _fork, plan, route_index = fork_plan_of(nodes, branch_key)
        if plan is None:
            logger.warning("approval flow branch invalid on advance. instance:%s branch:%s", instance.pk, branch_key)
            return
        branch = plan["branches"][route_index]
        following = next_in_branch(nodes, node.order, branch["end"], instance.form_data)
        if following is None:
            _complete_branch(instance, branch_key)
            return
        if _enter_node(instance, following, branch_key=branch_key):
            return
        # 无候选分支节点：fail-closed 阻塞（实例 current_node 保持汇聚节点），
        # 等待管理员修复配置/加签或撤回
        return
    while True:
        following = next_node(instance.flow, node.order, instance.form_data, node=node, version=version, nodes=nodes)
        if following is None:
            # 终态通过：当前节点任务已由本次动作处理完毕（含或签/比例会签的作废，
            # 失效集在调用点给出），实例到达终态后不存在遗留 PENDING 任务——
            # 此处无需再失效任何人的待办计数。
            if _finish_instance(instance, ApprovalInstance.Status.APPROVED):
                _notify([instance.creator], "approved", instance)
            return
        if getattr(following, "node_type", "approval") == "join":
            # 历史脏数据：线性走到汇聚节点（正常定义由 fork 分支完成驱动）。汇总即通过
            node = following
            continue
        if getattr(following, "node_type", "approval") == "fork":
            if not _enter_node(instance, following):
                _set_current(instance, following)
            return
        entered = _enter_node(instance, following)
        _set_current(instance, following)
        if entered:
            return
        # 无候选节点：fail-closed 阻塞在当前节点（不自动通过、不继续跳过），
        # 实例保持 PENDING，等待管理员修复审批人配置/加签或撤回。
        return
