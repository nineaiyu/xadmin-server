#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""敏感操作审批：通知、Webhook 事件与协议响应。"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from common.core.response import ApiResponse
from common.utils import get_logger

from .constants import (
    APPROVAL_NOTIFY_THROTTLE_SECONDS,
    APPROVAL_PENDING_CODE,
    APPROVAL_RESPONSE_TYPE,
)

logger = get_logger(__name__)


def notify_approvers(approval: Any, approvers: Any) -> None:
    """通知全部审批人（60s 节流，防重复提交刷屏）。"""
    from django.core.cache import cache

    from approval.notifications import ApprovalRequestMessage

    if not cache.add(f"approval_notify_{approval.pk}", 1, APPROVAL_NOTIFY_THROTTLE_SECONDS):
        return
    for user in approvers:
        try:
            ApprovalRequestMessage(user, "submitted", approval).publish(is_async=True)
        except Exception:  # noqa: BLE001 提交通知尽力而为，失败不影响审批受理
            logger.warning("send approval notify failed. approval:%s user:%s", approval.pk, user.pk, exc_info=True)


def notify_step(approval: Any, step: Any) -> None:
    """逐级通知：只通知该级候选人（按「单 + 级次」节流，防重复推进刷屏）。

    与 notify_approvers 的差异：多级链的待办归属随级次变化，通知对象必须是
    当前级候选人；节流键带上 order，避免第 1 级的节流窗口吞掉第 2 级的通知。
    """
    from django.core.cache import cache

    from approval.notifications import ApprovalRequestMessage

    if not cache.add(f"approval_notify_{approval.pk}_{step.order}", 1, APPROVAL_NOTIFY_THROTTLE_SECONDS):
        return
    for user in step.assignees.all():
        try:
            ApprovalRequestMessage(user, "submitted", approval).publish(is_async=True)
        except Exception:  # noqa: BLE001 逐级通知尽力而为，失败不影响流程推进
            logger.warning(
                "send approval level notify failed. approval:%s level:%s user:%s",
                approval.pk,
                step.order,
                user.pk,
                exc_info=True,
            )


def _emit_approval_event(event: str, approval: Any) -> None:
    """出站 Webhook：审批事件（emit 全程吞异常，不影响审批流转）。"""
    from open_platform.contracts import emit_webhook_event

    try:
        emit_webhook_event(
            event,
            {
                "approval_id": str(approval.pk),
                "module": approval.module,
                "path": approval.path,
                "status": approval.status,
                "creator": getattr(approval.creator, "username", ""),
            },
        )
    except Exception:  # noqa: BLE001 双保险（emit 自身已吞异常）
        logger.warning("emit approval webhook failed: %s", event, exc_info=True)


def notify_applicant(approval: Any, event: str) -> None:
    """向申请人推送审批结果（通过/驳回）。"""
    from approval.notifications import ApprovalRequestMessage

    if not approval.creator:
        return
    try:
        ApprovalRequestMessage(approval.creator, event, approval).publish(is_async=True)
    except Exception:  # noqa: BLE001 结果通知尽力而为，失败不影响审批结论落库
        logger.warning("send approval result failed. approval:%s event:%s", approval.pk, event, exc_info=True)


def pending_response(approval: Any) -> ApiResponse:
    """待审批协议响应：HTTP 412 + 业务码 1002 + type=approval_required。"""
    return ApiResponse(
        code=APPROVAL_PENDING_CODE,
        status=412,
        detail=_("Operation submitted for approval (No. {}), please retry after it is approved").format(
            str(approval.pk)[:8].upper()
        ),
        data={"approval_id": str(approval.pk), "status": approval.status},
        type=APPROVAL_RESPONSE_TYPE,
    )


def forbidden_response(detail: str) -> ApiResponse:
    return ApiResponse(code=403, status=403, detail=detail, type=APPROVAL_RESPONSE_TYPE)
