#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审批流的辅助动作：人工催办（urge）、加签（add_sign）与转交（transfer_task）。

职责边界：**不改变节点推进规则**的参与者侧动作——催办只发提醒、加签只给当前节点
追加候选、转交只替换当前待办的处理人（后续推进仍由 engine 的 approve/reject 驱动）。
与 engine 单向依赖：本模块复用其通知/待办计数失效/任务加载；engine 不反向依赖
本模块（包级 ``__init__`` 统一再导出）。拆分的另一动因是文件行数门禁。
"""

from typing import Any

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from approval.services.approval.display import user_display

from . import engine
from .conditions import _split_values
from .constants import _models, _users

# 人工催办节流窗口（秒）：同一实例内申请人在窗口内重复催办只发一次通知
URGE_THROTTLE_SECONDS = 600


def urge_instance(instance: Any, user: Any, message: str = "") -> Any:
    """人工催办：申请人（或超管）提醒当前节点审批人尽快处理。返回 (ok, detail)。

    - 仅申请人本人（或超管）、仅 PENDING 实例；
    - 通知对象 = 当前节点的待办任务处理人；无可催对象时拒绝（不占用节流窗口）；
    - 节流：同一实例 URGE_THROTTLE_SECONDS 内只发一次（防刷通知，缓存键随实例）。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    if instance.creator_id != user.pk and not getattr(user, "is_superuser", False):
        return False, str(_("Only the applicant can urge the application"))
    if instance.status != ApprovalInstance.Status.PENDING:
        return False, str(_("Only pending applications can be urged"))

    cache_key = f"approval_flow_urge_{instance.pk}"
    if not cache.add(cache_key, 1, URGE_THROTTLE_SECONDS):
        return False, str(_("Please do not urge repeatedly within {} minutes").format(URGE_THROTTLE_SECONDS // 60))

    pending = (
        ApprovalNodeTask.objects.filter(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        .select_related("assignee")
        .exclude(assignee=None)
    )
    targets = {task.assignee for task in pending}
    if not targets:
        cache.delete(cache_key)
        return False, str(_("There is no pending approver to urge"))

    engine._notify(targets, "urge", instance, extra=(message or "").strip()[:200])
    return True, None


def add_sign(instance: Any, user: Any, usernames: Any, comment: str = "") -> Any:
    """加签：在当前节点追加候选审批人（会签语义下新候选必须通过）。返回 (ok, detail)。

    权限：当前节点任一任务的处理人/被指派人或超管；不能加签申请人本人。
    并发安全：实例行锁使加签与同时发生的审批推进串行化（不会加到已被推进/终结的节点）。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task
    UserInfo = _users()

    names = _split_values(usernames)
    if not names:
        return False, str(_("Please select the approver to add"))

    with transaction.atomic():
        # 锁实例行并在锁内重新读取（状态与当前节点以锁内版本为准）
        instance = ApprovalInstance.objects.select_for_update().filter(pk=instance.pk).first()
        if instance is None:
            return False, str(_("The application does not exist"))
        if instance.status != ApprovalInstance.Status.PENDING:
            return False, str(_("Only pending applications can be counter-signed"))
        if instance.current_node_id is None:
            return False, str(_("The application has no active node"))

        node = instance.current_node
        if node.node_type != node.NodeType.APPROVAL:
            return False, str(_("Counter-sign is not supported while the application is in parallel branches"))
        if node.approve_type == node.ApproveType.OR:
            # 或签节点下任一审批人通过即流转，加签对「谁能推动节点」没有约束力
            # （新候选也会随首个通过被作废），语义弱化到没有意义 → 明确拒绝并给出替代路径
            return False, str(
                _(
                    "The current node is an OR-sign node: any approver can move it forward, "
                    "so counter-signing has no effect. Please use transfer instead"
                )
            )
        if node.approve_type == node.ApproveType.SEQ:
            return False, str(
                _("The current node uses sequential approval; counter-signing is not supported. Please use transfer")
            )
        is_participant = (
            ApprovalNodeTask.objects.filter(instance=instance, node=node)
            .filter(Q(assignee=user) | Q(actor=user))
            .exists()
        )
        if not (is_participant or user.is_superuser):
            return False, str(_("Only the current node approvers can counter-sign"))

        candidates = list(UserInfo.objects.filter(is_active=True, username__in=names).exclude(pk=instance.creator_id))
        if not candidates:
            return False, str(_("No available approver for counter-sign"))

        existing = set(
            ApprovalNodeTask.objects.filter(instance=instance, node=node)
            # 减签/转交产生的作废行与历史轮次不算“已在节点”：否则移除后无法再加签，
            # 退回重审后的上一轮候选也会被误判为仍在节点内
            .exclude(status=ApprovalNodeTask.Status.CANCELLED)
            .exclude(is_history=True)
            .values_list("assignee_id", flat=True)
        )
        added = []
        for candidate in candidates:
            if candidate.pk in existing:
                continue
            ApprovalNodeTask.objects.create(
                instance=instance,
                node=node,
                node_name=node.name,
                node_order=node.order,
                assignee=candidate,
                # 处理人显示名快照
                assignee_display=user_display(candidate),
                is_added=True,
                comment=(comment or "")[:255],
            )
            added.append(candidate)
        if not added:
            return False, str(_("The selected approver is already in the node"))

        engine._notify(added, "added", instance, extra=comment)
        engine._invalidate_pending_count(added)
        return True, None


def remove_sign(instance: Any, user: Any, task_pk: Any, comment: str = "") -> Any:
    """减签：移除加签追加的候选审批人（其待办作废，审计行保留）。返回 (ok, detail)。

    - 仅可移除 ``is_added=True`` 的加签行（流程定义解析出的初始候选属流程语义，
      不能通过减签改写——需要换人时用转交）；仅当前节点 / PENDING 任务；
    - 或签节点下加签本就无约束力（同 add_sign 拒绝口径），减签同样拒绝并引导转交；
    - 会签语义下减签即降低所需通过人数（剩余待办通过即流转）；比例会签与节点进度
      同口径排除已作废行（减签即时降低达标线；转交一出一进、总数不变）；
    - 移除成功后在实例行锁内按节点策略重结算（与人工通过同口径）：比例会签
      达标线降到已获票数时即时推进、会签待办清零时即时推进，未达标保持等待——
      否则已达标节点会挂起，剩余待办人的一票否决会把已满足比例的申请整单驳回；
    - 权限：当前节点任一任务的处理人/被指派人或超管；实例行锁与审批推进互斥。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task

    with transaction.atomic():
        instance = ApprovalInstance.objects.select_for_update().filter(pk=instance.pk).first()
        if instance is None:
            return False, str(_("The application does not exist"))
        if instance.status != ApprovalInstance.Status.PENDING:
            return False, str(_("Only pending applications can be counter-signed"))
        if instance.current_node_id is None:
            return False, str(_("The application has no active node"))

        node = instance.current_node
        if node.node_type != node.NodeType.APPROVAL:
            return False, str(_("Counter-sign is not supported while the application is in parallel branches"))
        if node.approve_type == node.ApproveType.OR:
            return False, str(
                _(
                    "The current node is an OR-sign node: any approver can move it forward, "
                    "so counter-signing has no effect. Please use transfer instead"
                )
            )
        is_participant = (
            ApprovalNodeTask.objects.filter(instance=instance, node=node)
            .filter(Q(assignee=user) | Q(actor=user))
            .exists()
        )
        if not (is_participant or user.is_superuser):
            return False, str(_("Only the current node approvers can counter-sign"))

        task = ApprovalNodeTask.objects.filter(pk=task_pk, instance=instance).first()
        if task is None:
            return False, str(_("The task does not exist"))
        if task.node_id != instance.current_node_id:
            return False, str(_("The task is not in the current node"))
        if task.status != ApprovalNodeTask.Status.PENDING:
            return False, str(_("The task has been processed"))
        if not task.is_added:
            return False, str(_("Only tasks added by counter-sign can be removed"))

        note = str(_("Removed by counter-sign removal"))
        if (comment or "").strip():
            note = f"{note}: {comment.strip()[:200]}"
        updated = ApprovalNodeTask.objects.filter(pk=task.pk, status=ApprovalNodeTask.Status.PENDING).update(
            status=ApprovalNodeTask.Status.CANCELLED,
            comment=note[:255],
            updated_time=timezone.now(),
        )
        if not updated:
            return False, str(_("The task has been processed"))

        removed = [task.assignee] if task.assignee_id else []
        if removed:
            engine._notify(removed, "sign_removed", instance, extra=task.node_name)
        # 移除成功后重结算：减签即时降低比例会签达标线/会签所需人数，可能「移除
        # 瞬间已达标」或「待办清零」——不在锁内结算的话节点会挂起（比例已满足
        # 却不推进，剩余待办人的一票否决可把申请整单驳回）。此处已在实例行锁
        # 事务内，直接复用人工通过的结算口径（推进或保持等待；终态跃迁仍有
        # _finish_instance CAS 兜底，不会把已终态实例再推进）。
        invalidated = {task.assignee_id} if task.assignee_id else set()
        invalidated.update(engine._settle_node_after_approve(instance, node, task.branch_key))
        engine._invalidate_pending_count(invalidated)
        return True, None


def transfer_task(task_pk: Any, user: Any, to_username: str, comment: str = "") -> Any:
    """转交：把当前待办转给另一名用户处理（一次性，区别于长期「委托」）。返回 (ok, detail)。

    - 权限：任务处理人本人或超管；仅 PENDING 任务 / PENDING 实例 / 当前节点；
    - 目标：启用用户，且非申请人本人（申请人不能审批自己的申请）、非当前处理人；
    - 审计：原任务置 CANCELLED（comment 注明转交给谁，保留在流转时间线），
      新任务 `delegate_from` = 原处理人（时间线据此标注「由 X 代理」）+ comment 记转交说明；
    - 通知：新处理人（transferred）；两人待办计数缓存失效。
    """
    ApprovalInstance, ApprovalNodeTask = _models().Instance, _models().Task
    UserInfo = _users()

    username = (to_username or "").strip()
    if not username:
        return False, str(_("Please select the user to transfer to"))

    with transaction.atomic():
        task = engine._load_task(task_pk)
        if task is None:
            return False, str(_("The task does not exist"))
        instance = ApprovalInstance.objects.select_for_update().filter(pk=task.instance_id).first()
        if instance is None:
            return False, str(_("The application does not exist"))
        if task.status != ApprovalNodeTask.Status.PENDING:
            return False, str(_("The task has been processed"))
        if instance.status != ApprovalInstance.Status.PENDING:
            return False, str(_("The application has been finished"))
        if task.assignee_id != user.pk and not getattr(user, "is_superuser", False):
            return False, str(_("This task is not assigned to you"))
        if not engine._task_on_active_node(instance, task):
            return False, str(_("The task is not in the current node"))

        target = UserInfo.objects.filter(is_active=True, username=username).first()
        if target is None:
            return False, str(_("The target user does not exist or is disabled"))
        if target.pk == instance.creator_id:
            return False, str(_("The applicant cannot approve their own application"))
        if target.pk == task.assignee_id:
            return False, str(_("The task is already assigned to this user"))
        existing = (
            ApprovalNodeTask.objects.filter(instance=instance, node=task.node, assignee=target)
            .exclude(status=ApprovalNodeTask.Status.CANCELLED)
            .exclude(is_history=True)
            .exists()
        )
        if existing:
            # 目标已在当前节点（待办或已投）：再转交会产生重复票/双份待办，
            # 会签与比例会签的达标线被同一人重复满足
            return False, str(_("The selected approver is already in the node"))

        now = timezone.now()
        note = (comment or "").strip()[:200]
        # CAS 作废原任务：并发下同一待办只能被转交/处理一次
        transferred_note = str(_("Transferred to {}")).format(target.nickname or target.username)
        updated = ApprovalNodeTask.objects.filter(pk=task.pk, status=ApprovalNodeTask.Status.PENDING).update(
            status=ApprovalNodeTask.Status.CANCELLED,
            comment=transferred_note[:255],
            updated_time=now,
        )
        if not updated:
            return False, str(_("The task has been processed"))

        ApprovalNodeTask.objects.create(
            instance=instance,
            node=task.node,
            node_name=task.node_name,
            node_order=task.node_order,
            assignee=target,
            # 处理人显示名快照
            assignee_display=user_display(target),
            # 复用「原处理人」字段：时间线据此标注来源；该任务非加签所得（is_added=False）
            delegate_from=task.assignee,
            comment=note[:255],
            # 转交保留原序号与分支归属：依次会签的下一人推算/汇聚判定不受影响
            sequence=task.sequence,
            branch_key=task.branch_key,
        )
        engine._notify([target], "transferred", instance, extra=note)
        previous = [task.assignee] if task.assignee_id else []
        engine._invalidate_pending_count([target, *previous])
        return True, None
