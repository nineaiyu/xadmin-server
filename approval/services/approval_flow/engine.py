#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全量审批流引擎：实例发起与任务动作（通过 / 驳回 / 撤回）。

节点推进原语见 ``engine_nodes``，事件与通知见 ``engine_events``；两者经本模块再导出，
``approval.services.approval_flow.engine`` 的既有导入面保持不变。
"""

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
from .conditions import resolve_assignee_pairs, resolve_assignees, simulate_path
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
from .engine_nodes import (
    _advance,  # 节点结算后推进（_settle_node_after_approve 调用）
    _enter_node,  # create_instance 进入首节点（测试按 engine._enter_node 打桩）
)
from .engine_nodes import (
    _complete_branch as _complete_branch,  # noqa: F401 显式再导出（节点推进原语调用面不变）
)
from .engine_nodes import (
    _instance_version as _instance_version,  # noqa: F401 显式再导出（returns 按 engine 路径导入）
)
from .engine_nodes import (
    _set_current as _set_current,  # noqa: F401 显式再导出（节点推进原语调用面不变）
)
from .engine_nodes import (
    _start_fork as _start_fork,  # noqa: F401 显式再导出（节点推进原语调用面不变）
)
from .form_validation import validate_form

logger = get_logger(__name__)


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
