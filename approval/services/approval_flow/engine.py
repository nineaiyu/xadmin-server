#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全量审批流引擎：实例推进（发起 / 通过 / 驳回 / 撤回 / 加签）。"""

from typing import TYPE_CHECKING, Any

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from approval.services.approval.display import user_display
from common.utils import get_logger

if TYPE_CHECKING:  # 仅类型检查期导入：运行期模型一律经 _models() 惰性取数
    from approval.models.approval import ApprovalFlow, ApprovalInstance
    from identity.models import UserInfo

from .assignees import (
    _no_approver_detail as _no_approver_detail,  # noqa: PLC0414 显式再导出（engine 调用面与外部引用保持）
)
from .assignees import (
    _resolve_instance_cc as _resolve_instance_cc,
)
from .conditions import (
    next_node,
    ordered_nodes,
    resolve_assignee_pairs,
    resolve_assignees,
    simulate_path,
)
from .constants import _models, _users, return_count_reset_enabled
from .engine_events import (  # noqa: F401 再导出：事件/通知调用面保持不变
    _alert_no_approver as _alert_no_approver,
)
from .engine_events import (
    _cancel_pending_tasks as _cancel_pending_tasks,  # noqa: F401 显式再导出（PEP 484 语义）
)
from .engine_events import (
    _emit_flow_event as _emit_flow_event,  # noqa: F401 显式再导出（PEP 484 语义）
)
from .engine_events import (
    _finish_instance as _finish_instance,  # noqa: F401 显式再导出（PEP 484 语义）
)
from .engine_events import (
    _invalidate_pending_count as _invalidate_pending_count,  # noqa: F401 显式再导出（PEP 484 语义）
)
from .engine_events import (
    _notify as _notify,  # noqa: F401 显式再导出（PEP 484 语义）
)
from .engine_events import (
    _notify_business_finished as _notify_business_finished,  # noqa: F401 显式再导出（PEP 484 语义）
)
from .form_validation import validate_form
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


def _validated_source_instance(source_instance: Any, applicant: Any, flow: Any) -> Any:
    """驳回重提的原单关联：只接受「同申请人 + 同流程」的原实例，否则忽略。"""
    if not source_instance:
        return None
    ApprovalInstance = _models().Instance
    from django.core.exceptions import ValidationError as DjangoValidationError

    try:
        source = ApprovalInstance.objects.filter(pk=source_instance).first()
    except (TypeError, ValueError, DjangoValidationError):
        return None
    if source is None or source.creator_id != applicant.pk or source.flow_id != flow.pk:
        return None
    return source


def _normalized_node_assignees(
    path: list[Any], applicant: Any, node_assignees: Any
) -> tuple[dict[str, list[str]] | None, str | None]:
    """发起人自选审批人校验：逐 select 节点要求非空、有效、在候选池内。

    返回 (快照, error)：快照形如 ``{"<order>": ["username", ...]}``；仅保留路径上
    select 节点的选择（非路径 / 非 select 的选择忽略）。选择顺序即依次会签顺序。
    """
    UserInfo = _users()
    raw = node_assignees if isinstance(node_assignees, dict) else {}
    normalized: dict[str, list[str]] = {}
    for node in path:
        if getattr(node, "node_type", "approval") != "approval":
            continue
        if node.assignee_type != node.AssigneeType.SELECT:
            continue
        values = raw.get(str(node.order)) or raw.get(node.order) or []
        if isinstance(values, str):
            values = values.replace("，", ",").split(",")
        identifiers = []
        for item in values:
            text = str(item or "").strip()
            if text and text not in identifiers:
                identifiers.append(text)
        if not identifiers:
            return None, str(_("Please select an approver for node {}").format(node.name))
        from django.db.models import Q

        pks = [int(text) for text in identifiers if text.isdigit() and len(text) <= 18]
        query = Q(username__in=identifiers)
        if pks:
            query |= Q(pk__in=pks)
        users = list(UserInfo.objects.filter(query, is_active=True))
        by_name = {user.username: user for user in users}
        by_pk = {str(user.pk): user for user in users}
        chosen = [by_name.get(text) or by_pk.get(text) for text in identifiers]
        if any(user is None for user in chosen):
            return None, str(_("The selected approver does not exist or is disabled"))
        if any(user is not None and user.pk == applicant.pk for user in chosen):
            return None, str(_("The applicant cannot approve their own application"))
        pool = {
            str(item).strip()
            for item in str(node.assignee_value or "").replace("，", ",").split(",")
            if str(item).strip()
        }
        if pool and any(user is not None and user.username not in pool for user in chosen):
            return None, str(_("The selected approver is not in the candidate pool of node {}").format(node.name))
        normalized[str(node.order)] = identifiers[:20]
    return normalized, None


def create_instance(
    *,
    flow: ApprovalFlow,
    applicant: UserInfo,
    title: str,
    form_data: dict[str, Any],
    biz_type: str = "",
    biz_id: str = "",
    cc_users: list[str] | None = None,
    source_instance: Any = None,
    node_assignees: Any = None,
) -> tuple[ApprovalInstance | None, str | None]:
    """发起申请：校验表单与全部可达节点候选，建实例并进入首节点。

    返回 (instance, error)：error 为 None 表示成功。候选校验 fail-closed——
    任一可达节点无人可审即拒绝发起（避免在途中卡死或静默放行）。

    biz_type/biz_id：业务模块挂钩点——传入后实例与业务行绑定，
    终态时经 ``approval_instance_finished`` 信号回写业务状态；留空 = 引擎自带
    表单的独立申请（历史行为不变）。

    cc_users：发起时追加的抄送人（用户 pk 列表）；实例抄送人 = 可达节点
    ``cc_users`` 并集 + 本参数，落实例快照并即时知会（终态再次知会）。

    node_assignees：发起人自选审批人（``{"<node order>": ["username", ...]}``）；
    路径上 assignee_type=select 的节点必须提供且满足候选池约束，快照随实例保存。

    source_instance：驳回重提时的原实例（仅当原单属于同一申请人且同一流程时
    建立关联，避免被伪造 pk 关联他人单据）。

    事务边界：发起链路整体在一个事务内（校验失败提前返回，不产生写入），中途异常
    整体回滚——不会留下「PENDING 但无任何节点任务」的卡死单；业务接入方无需自行
    包事务（嵌套 atomic 即 savepoint，无害）。

    版本化：流程行加锁后再模拟路径，保证「路径所求的节点集」与「实例钉住的
    flow_version」一致（与并发改版串行化）；实例按钉住版本推进，改版不影响在途单。
    """
    ApprovalFlow, ApprovalInstance = _models().Flow, _models().Instance

    with transaction.atomic():
        flow = ApprovalFlow.objects.select_for_update().filter(pk=flow.pk).first()
        if flow is None:
            return None, str(_("The flow does not exist"))
        if not flow.is_active:
            return None, str(_("The flow is disabled"))
        if not flow.user_can_initiate(applicant):
            return None, str(_("You are not allowed to initiate this flow"))
        error = validate_form(flow, form_data, applicant)
        if error:
            return None, error
        path = simulate_path(flow, form_data)
        if path is None:
            return None, str(_("The flow routes are invalid or contain a loop, please contact the administrator"))
        if not path:
            return None, str(_("The flow has no available node"))
        normalized_assignees, error = _normalized_node_assignees(path, applicant, node_assignees)
        if error:
            return None, error
        for node in path:
            if getattr(node, "node_type", "approval") != "approval":
                continue
            if not resolve_assignees(node, applicant, form_data, normalized_assignees):
                return None, _no_approver_detail(node, applicant)

        source = _validated_source_instance(source_instance, applicant, flow)
        instance = ApprovalInstance.objects.create(
            flow=flow,
            flow_name=flow.name,
            title=(title or "").strip()[:128],
            form_data=form_data or {},
            creator=applicant,
            current_node=path[0],
            flow_version=flow.version,
            biz_type=(biz_type or "")[:64],
            biz_id=str(biz_id or "")[:64],
            source_instance=source,
            node_assignees=normalized_assignees or {},
        )
        cc_list = _resolve_instance_cc(path, applicant, cc_users)
        if cc_list:
            instance.cc_users.set(cc_list)
            _notify(cc_list, "cc", instance)
        _enter_node(instance, path[0])
        _emit_flow_event("flow.submitted", instance)
    return instance, None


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


def _load_task(task_pk: Any) -> Any:
    ApprovalNodeTask = _models().Task

    return ApprovalNodeTask.objects.select_related("instance", "node", "assignee", "actor").filter(pk=task_pk).first()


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
        node_tasks = ApprovalNodeTask.objects.filter(instance=instance, node=node)
        if return_count_reset_enabled():
            node_tasks = node_tasks.exclude(is_history=True)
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
        total = node_tasks.count()
        approved = node_tasks.filter(status=ApprovalNodeTask.Status.APPROVED).count()
        pending = node_tasks.filter(status=ApprovalNodeTask.Status.PENDING).count()
        required = -(-total * (node.approve_ratio or 100) // 100)  # ceil
        if approved >= required:
            invalidated.update(_cancel_pending_tasks(instance, node=node))
            _advance(instance, node, branch_key)
        elif approved + pending < required:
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


def approve_task(task_pk: Any, user: Any, comment: str = "") -> Any:
    """通过当前待办任务：或签任一通过/会签全部通过后推进。返回 (ok, detail)。

    并发安全：实例行锁（select_for_update）使同一实例的并发审批串行化——两个
    审批人几乎同时通过时不会重复推进（下一节点重复建任务组）。sqlite（测试
    环境）忽略行锁，此时退化到「任务级 CAS + 终态 CAS」兜底。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    with transaction.atomic():
        task = _load_task(task_pk)
        if task is None:
            return False, str(_("The task does not exist"))
        if task.status != ApprovalNodeTask.Status.PENDING:
            return False, str(_("The task has been processed"))
        # 锁实例行并在锁内重新读取（锁外拿到的是快照，可能已被并发请求推进）
        instance = ApprovalInstance.objects.select_for_update().filter(pk=task.instance_id).first()
        if instance is None:
            return False, str(_("The application does not exist"))
        if instance.status != ApprovalInstance.Status.PENDING:
            return False, str(_("The application has been finished"))
        if task.assignee_id != user.pk:
            return False, str(_("This task is not assigned to you"))
        if instance.creator_id == user.pk:
            return False, str(_("The applicant cannot approve their own application"))
        if not _task_on_active_node(instance, task):
            return False, str(_("The task is not in the current node"))
        if task.node is None:
            # 节点行缺失（改版只收口不删除，理论不可达；沿用 fail-closed 兜底历史数据）
            return False, str(_("The node has been removed, please contact the administrator"))

        now = timezone.now()
        updated = ApprovalNodeTask.objects.filter(pk=task.pk, status=ApprovalNodeTask.Status.PENDING).update(
            status=ApprovalNodeTask.Status.APPROVED,
            actor=user,
            actor_display=user_display(user),
            comment=(comment or "")[:255],
            acted_at=now,
            updated_time=now,
        )
        if not updated:
            return False, str(_("The task has been processed"))

        node = task.node
        # 精确失效集：处理人自己 + 被作废任务的 assignee（新节点候选人在 _enter_node 内失效）
        invalidated = {user.pk}
        invalidated.update(_settle_node_after_approve(instance, node, task.branch_key))
        _invalidate_pending_count(invalidated)
        return True, None


def reject_task(task_pk: Any, user: Any, reason: str) -> Any:
    """驳回：任务置 REJECTED、实例驳回（终态）、其余待办作废、通知申请人。返回 (ok, detail)。"""
    reason = (reason or "").strip()
    if not reason:
        return False, str(_("Rejection reason is required"))

    with transaction.atomic():
        return _reject_task_locked(task_pk, user, reason)


def _reject_task_locked(task_pk: Any, user: Any, reason: str) -> Any:
    """驳回主体（调用方已进入事务：实例行锁保证并发串行化）。"""
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    task = _load_task(task_pk)
    if task is None:
        return False, str(_("The task does not exist"))
    if task.status != ApprovalNodeTask.Status.PENDING:
        return False, str(_("The task has been processed"))
    instance = ApprovalInstance.objects.select_for_update().filter(pk=task.instance_id).first()
    if instance is None:
        return False, str(_("The application does not exist"))
    if instance.status != ApprovalInstance.Status.PENDING:
        return False, str(_("The application has been finished"))
    if task.assignee_id != user.pk:
        return False, str(_("This task is not assigned to you"))
    if not _task_on_active_node(instance, task):
        return False, str(_("The task is not in the current node"))
    if instance.creator_id == user.pk:
        return False, str(_("The applicant cannot approve their own application"))
    if task.node is None:
        return False, str(_("The node has been removed, please contact the administrator"))

    now = timezone.now()
    updated = ApprovalNodeTask.objects.filter(pk=task.pk, status=ApprovalNodeTask.Status.PENDING).update(
        status=ApprovalNodeTask.Status.REJECTED,
        actor=user,
        actor_display=user_display(user),
        comment=reason[:255],
        acted_at=now,
        updated_time=now,
    )
    if not updated:
        return False, str(_("The task has been processed"))

    # 精确失效集：处理人自己 + 被作废任务（整单全部 PENDING）的 assignee
    invalidated = {user.pk}
    invalidated.update(_cancel_pending_tasks(instance))
    if _finish_instance(instance, ApprovalInstance.Status.REJECTED, reason=reason):
        _notify([instance.creator], "rejected", instance, extra=reason)
    _invalidate_pending_count(invalidated)
    return True, None


def cancel_instance(instance: Any, user: Any) -> Any:
    """撤回：申请人本人或超管、仅 PENDING；待办作废并通知当前节点审批人。返回 (ok, detail)。

    超管放行用于运营清障：演示/离职账号发起的在途单若无人可撤回，可请管理员代为
    撤回终止（流程改版自绑定版本起不再受在途单阻塞，此处只为尽早收敛脏单）。
    """
    with transaction.atomic():
        return _cancel_instance_locked(instance, user)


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
