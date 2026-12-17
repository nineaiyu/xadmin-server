#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全量审批流引擎：实例发起与任务动作（通过 / 驳回 / 撤回）。

节点推进原语见 ``engine_nodes``，节点结算与撤回主体见 ``engine_settle``，事件与通知见
``engine_events``；三者经本模块再导出，``approval.services.approval_flow.engine`` 的
既有导入面保持不变。
"""

from typing import TYPE_CHECKING, Any

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from approval.services.approval.display import user_display
from common.core.modules import is_module_enabled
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
from .conditions import resolve_assignees, simulate_path
from .constants import _models, _users, normalize_task_pk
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
    _advance as _advance,  # noqa: F401 显式再导出（节点结算原语调用面不变）
)
from .engine_nodes import (
    _complete_branch as _complete_branch,  # noqa: F401 显式再导出（节点推进原语调用面不变）
)
from .engine_nodes import (
    _enter_node,  # create_instance 进入首节点（测试按 engine._enter_node 打桩）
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
from .engine_settle import (
    _cancel_instance_locked as _cancel_instance_locked,  # cancel_instance 撤回主体
)
from .engine_settle import (
    # approve_task 节点结算（extra_actions / periodic 按本路径导入）
    _settle_node_after_approve as _settle_node_after_approve,
)
from .engine_settle import (
    # _locked_pending_task / extra_actions 活动节点判定
    _task_on_active_node as _task_on_active_node,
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

        # isdecimal 而非 isdigit：上标数字（如「²」）.isdigit 为真但 int() 抛错
        pks = [int(text) for text in identifiers if text.isdecimal() and len(text) <= 18]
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
    # 模块裁剪：审批流引擎停用时，业务模块的内部服务调用同样 fail-closed
    # （HTTP 网关只拦审批流自身路由，跨模块直接调本入口不经网关）。
    if not is_module_enabled("approval_flow"):
        return None, str(_("The approval flow module is disabled, unable to initiate approval"))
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
    """按主键加载任务（含关联）；主键形态非法时返回 None（视同任务不存在）。"""
    ApprovalNodeTask = _models().Task

    normalized = normalize_task_pk(task_pk)
    if normalized is None:
        return None
    queryset = ApprovalNodeTask.objects.select_related("instance", "node", "assignee", "actor")
    return queryset.filter(pk=normalized).first()


def _locked_pending_task(task_pk: Any, user: Any) -> tuple[Any, Any, str | None]:
    """在实例行锁内复核任务可处理性（通过 / 驳回共用的守卫序列）。

    调用方必须已进入事务；返回 ``(task, instance, error)``，error 非空时不做任何
    写入。守卫顺序即错误优先级：任务存在 → 未处理 → 实例在途 → 归属 → 活动节点
    → 非申请人自审 → 节点存在。两个入口共用同一序列，避免新增守卫只改一处造成漂移。

    主键形态在 ``_load_task`` 内先行归一（畸形值按「任务不存在」拒绝，不抛 500）。
    「节点存在」守卫只对并行分支任务可达（非分支任务在活动节点守卫处已拒绝），
    详见该守卫处的注释。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    task = _load_task(task_pk)
    if task is None:
        return None, None, str(_("The task does not exist"))
    if task.status != ApprovalNodeTask.Status.PENDING:
        return None, None, str(_("The task has been processed"))
    # 锁实例行并在锁内重新读取（锁外拿到的是快照，可能已被并发请求推进）
    instance = ApprovalInstance.objects.select_for_update().filter(pk=task.instance_id).first()
    if instance is None:
        return None, None, str(_("The application does not exist"))
    if instance.status != ApprovalInstance.Status.PENDING:
        return None, None, str(_("The application has been finished"))
    if task.assignee_id != user.pk:
        return None, None, str(_("This task is not assigned to you"))
    if not _task_on_active_node(instance, task):
        return None, None, str(_("The task is not in the current node"))
    if instance.creator_id == user.pk:
        return None, None, str(_("The applicant cannot approve their own application"))
    if task.node is None:
        # 节点行缺失（改版只收口不删除，仅历史脏数据会出现）：非分支任务在上面的
        # 「活动节点」守卫处已先行 fail-closed（node_id 为空必不等于 current_node），
        # 本分支兜住的是**并行分支内**的此类任务（分支任务以 branch_key 判定活动，
        # 不比较 current_node）。保留此守卫只为给出「节点已删除」的可操作提示，两类
        # 拒绝都是 fail-closed，不存在放行路径。
        return None, None, str(_("The node has been removed, please contact the administrator"))
    return task, instance, None


def _locked_pending_instance(instance: Any, status_error: str, parallel_error: str) -> tuple[Any, Any, str | None]:
    """在实例行锁内复核「在途 + 当前节点可操作」（加签 / 减签 / 退回共用的守卫序列）。

    调用方必须已进入事务；返回 ``(instance, node, error)``，error 非空时不做任何
    写入。守卫顺序即错误优先级：实例存在 → 在途 → 有当前节点 → 节点是审批节点。

    两段文案由调用方传入（``status_error`` / ``parallel_error``），保持各动作既有
    提示不变；并行区域（当前节点固定在汇聚节点 / 阻塞在网关）不支持参与者侧动作。
    """
    ApprovalInstance, ApprovalFlowNode = _models().Instance, _models().Node

    instance = ApprovalInstance.objects.select_for_update().filter(pk=instance.pk).first()
    if instance is None:
        return None, None, str(_("The application does not exist"))
    if instance.status != ApprovalInstance.Status.PENDING:
        return None, None, str(status_error)
    node = instance.current_node
    if instance.current_node_id is None or node is None:
        return None, None, str(_("The application has no active node"))
    if getattr(node, "node_type", ApprovalFlowNode.NodeType.APPROVAL) != ApprovalFlowNode.NodeType.APPROVAL:
        return None, None, str(parallel_error)
    return instance, node, None


def approve_task(task_pk: Any, user: Any, comment: str = "") -> Any:
    """通过当前待办任务：或签任一通过/会签全部通过后推进。返回 (ok, detail)。

    并发安全：实例行锁（select_for_update）使同一实例的并发审批串行化——两个
    审批人几乎同时通过时不会重复推进（下一节点重复建任务组）。sqlite（测试
    环境）忽略行锁，此时退化到「任务级 CAS + 终态 CAS」兜底。
    """
    ApprovalNodeTask = _models().Task

    with transaction.atomic():
        task, instance, error = _locked_pending_task(task_pk, user)
        if error:
            return False, error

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
        task, instance, error = _locked_pending_task(task_pk, user)
        if error:
            return False, error
        ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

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
