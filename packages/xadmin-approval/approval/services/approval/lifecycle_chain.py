#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""敏感操作审批：多级审批链的通过 / 驳回推进（自 lifecycle.py 拆分，行为不变）。

供 lifecycle.py 的 approve_request / reject_request 在 current_level > 0 时调用。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from .approved_actions import run_on_approved
from .chains import can_act, current_step, sync_current_level
from .display import user_display
from .notify import _emit_approval_event, notify_applicant, notify_step
from .queries import invalidate_pending_count_cache


def _approve_chain(approval: Any, user: Any, comment: str) -> Any:
    """多级链通过：标记当前级 → 推进下一级；末级通过才落整单终态（供 approve_request 调用）。

    ``ApprovalRequestStep.approver/acted_at`` 是**展示用**的「最近处理人」快照：或签
    与只有一名候选人的级次即该级的实际审批人，会签未齐票时会被每票覆盖成最后一人。
    权威留痕是 ``ApprovalRequestStepAction``（逐人一行，受 ``(step, approver)`` 唯一
    约束），统计与审计一律以动作行为准；不要用 step.approver 判定「谁通过了本级」。
    """
    from django.db import transaction
    from django.utils import timezone

    from approval.models import ApprovalRequest, ApprovalRequestStep, ApprovalRequestStepAction

    if approval.status != ApprovalRequest.Status.PENDING:
        return False, _("Only pending requests can be approved")
    if approval.creator_id == user.pk:
        return False, _("The applicant cannot approve their own request")
    if not can_act(approval, user):
        # 会签已通过者会落在这里（can_act 对已处理者返回 False）：
        # 前端按钮已隐藏，此处兜住并发/重放，给出精准提示
        level = current_step(approval)
        if (
            level is not None
            and level.approve_type == ApprovalRequestStep.ApproveType.AND
            and level.actions.filter(approver=user).exists()
        ):
            return False, _("You have already handled the current level")
        return False, _("You are not the approver of the current level")

    now = timezone.now()
    with transaction.atomic():
        # 行锁串行化同级的并发通过：会签计数必须基于「已提交」的动作行，
        # 无锁时两个审批人各自只看到自己的动作 → 都判「等待其他人」，
        # 提交后动作已齐但节点仍 PENDING 且无人可再操作（会签永久卡死）
        step = (
            approval.steps.select_for_update()
            .filter(order=approval.current_level, status=ApprovalRequestStep.Status.PENDING)
            .first()
        )
        if step is None:
            return False, _("The current approval level is no longer pending")
        # 逐人动作留痕（或签/会签一致）：同一人重复提交被唯一约束挡住
        _action, created = ApprovalRequestStepAction.objects.get_or_create(
            step=step,
            approver=user,
            defaults={
                "status": ApprovalRequestStepAction.Status.APPROVED,
                "comment": (comment or "")[:255] or None,
                "approver_display": user_display(user),
            },
        )
        if not created:
            return False, _("You have already handled the current level")
        if step.approve_type == ApprovalRequestStep.ApproveType.AND:
            # 会签：全员通过才推进；未齐时该级保持 PENDING（当前级不变，等待其余候选人）。
            # step.approver 随之被每票覆盖为最后一人（展示用快照，见本函数 docstring），
            # 逐人留痕以 ApprovalRequestStepAction 为准。
            approved_count = step.actions.filter(status=ApprovalRequestStepAction.Status.APPROVED).count()
            required = step.assignees.count()
            if approved_count < required:
                ApprovalRequestStep.objects.filter(pk=step.pk).update(
                    approver=user,
                    approver_display=user_display(user),
                    comment=(comment or "")[:255] or None,
                    acted_at=now,
                    updated_time=now,
                )
                return True, _("Your approval has been recorded, waiting for other approvers ({done}/{total})").format(
                    done=approved_count, total=required
                )
        updated = ApprovalRequestStep.objects.filter(pk=step.pk, status=ApprovalRequestStep.Status.PENDING).update(
            status=ApprovalRequestStep.Status.APPROVED,
            approver=user,
            approver_display=user_display(user),
            comment=(comment or "")[:255] or None,
            acted_at=now,
            updated_time=now,
        )
        if not updated:
            # 并发落败：同一级已被他人处理，回读真实状态供调用方展示
            approval.refresh_from_db(fields=["status", "current_level"])
            return False, _("Only pending requests can be approved")
        nxt = (
            approval.steps.filter(status=ApprovalRequestStep.Status.PENDING)
            .filter(order__gt=step.order)
            .order_by("order")
            .first()
        )
        if nxt is not None:
            # 中间级：整单保持 PENDING，仅切换当前级并通知下一级候选人
            sync_current_level(approval, nxt)
            notify_step(approval, nxt)
            invalidate_pending_count_cache()
            return True, None
        # 末级通过：整单终态 + 令牌有效期（申请人可在有效期内重发原请求）
        ok, detail = _finalize_chain_approval(approval, user, now)
        if not ok:
            return False, detail

    invalidate_pending_count_cache()
    notify_applicant(approval, "approved")
    _emit_approval_event("approval.approved", approval)
    # 自动完成：登记了通过后动作的路径在此落库，申请人无需再手动重放
    run_on_approved(approval, user)
    return True, None


def _finalize_chain_approval(approval: Any, user: Any, now: Any) -> Any:
    """末级通过：主单条件更新为 APPROVED 并同步内存态与当前级（调用方持有事务与行锁）。

    CAS 落败（已被撤回/驳回/置过期）返回错误：终态唯一性优先——通知 / 事件 / 自动落库
    一律不执行，否则 DB 已是 CANCELLED/EXPIRED 的单仍会收到「已通过」通知并触发业务落库
    （已撤销的操作被系统代执行）。
    """
    import datetime

    from approval.models import ApprovalRequest
    from common.core.config import SysConfig

    expired_at = now + datetime.timedelta(seconds=int(SysConfig.APPROVAL_TOKEN_TTL))
    finalized = ApprovalRequest.objects.filter(pk=approval.pk, status=ApprovalRequest.Status.PENDING).update(
        status=ApprovalRequest.Status.APPROVED,
        approver=user,
        approver_display=user_display(user),
        approved_at=now,
        expired_at=expired_at,
        updated_time=now,
    )
    if not finalized:
        approval.refresh_from_db(fields=["status"])
        return False, _("Only pending requests can be approved")
    sync_current_level(approval, None)
    approval.status = ApprovalRequest.Status.APPROVED
    approval.approver = user
    approval.approved_at = now
    approval.expired_at = expired_at
    return True, None


def _reject_chain(approval: Any, user: Any, reason: str) -> Any:
    """多级链驳回：当前级置 REJECTED、其余在途级作废、整单终止（供 reject_request 调用）。"""
    from django.db import transaction
    from django.utils import timezone

    from approval.models import ApprovalRequest, ApprovalRequestStep, ApprovalRequestStepAction

    if approval.status != ApprovalRequest.Status.PENDING:
        return False, _("Only pending requests can be rejected")
    if approval.creator_id == user.pk:
        return False, _("The applicant cannot approve their own request")
    if not can_act(approval, user):
        return False, _("You are not the approver of the current level")

    now = timezone.now()
    with transaction.atomic():
        step = approval.steps.filter(order=approval.current_level, status=ApprovalRequestStep.Status.PENDING).first()
        if step is not None:
            # 驳回留痕（会签场景：任一人驳回即整单终止，动作记录一并保留）
            ApprovalRequestStepAction.objects.get_or_create(
                step=step,
                approver=user,
                defaults={
                    "status": ApprovalRequestStepAction.Status.REJECTED,
                    "comment": (reason or "")[:255] or None,
                    "approver_display": user_display(user),
                },
            )
        updated = ApprovalRequestStep.objects.filter(
            request=approval, order=approval.current_level, status=ApprovalRequestStep.Status.PENDING
        ).update(
            status=ApprovalRequestStep.Status.REJECTED,
            approver=user,
            approver_display=user_display(user),
            comment=(reason or "")[:255] or None,
            acted_at=now,
            updated_time=now,
        )
        if not updated:
            approval.refresh_from_db(fields=["status", "current_level"])
            return False, _("Only pending requests can be rejected")
        # 其余在途级统一作废（驳回即终止，一期不做「回退上一节点」）
        ApprovalRequestStep.objects.filter(request=approval, status=ApprovalRequestStep.Status.PENDING).update(
            status=ApprovalRequestStep.Status.CANCELLED, updated_time=now
        )
        finalized = ApprovalRequest.objects.filter(pk=approval.pk, status=ApprovalRequest.Status.PENDING).update(
            status=ApprovalRequest.Status.REJECTED,
            approver=user,
            approver_display=user_display(user),
            approved_at=now,
            reason=(reason or "")[:255],
            updated_time=now,
        )
        if not finalized:
            # 并发落败：整单已被撤回/通过/置过期——终态唯一性优先，通知与事件不执行
            # （同链式通过路径口径：CAS 成功才发通知/事件）
            approval.refresh_from_db(fields=["status"])
            return False, _("Only pending requests can be rejected")
        sync_current_level(approval, None)

    approval.status = ApprovalRequest.Status.REJECTED
    approval.approver = user
    approval.approved_at = now
    approval.reason = (reason or "")[:255]
    invalidate_pending_count_cache()
    notify_applicant(approval, "rejected")
    _emit_approval_event("approval.rejected", approval)
    return True, None
