#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""受限动作执行编排（白名单 + 参数重校验 + 权限双门 + 审批协议 + 审计 + 落库）。

视图层只留请求参数解析与响应封装，执行主体归位到本模块：

- 前置：配额 fail-closed（审批前置直接拒绝，不产生半执行）；
- 解析：白名单 + 可用性 + 业务权限点 + 参数重校验（不信任前端回传）→ 审计；
- 审批：动作声明需要审批时复用 412 一次性令牌协议（放行返回 None）；
- 执行：同一意图幂等（重复提交返回首次结果，force 为显式重发通道）→ 审计；
- 收尾：（聊天室来源）结果回写房间 /（助手页来源）落 AiChatMessage。

权限判定、配额口径、审计字段、异常文案与下沉前逐字一致。
"""

from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger, parse_bool

logger = get_logger(__name__)


def persist_action_message(
    user: Any, content: str, extra: dict[str, Any], reasoning: str = "", conversation: Any = None
) -> dict[str, Any]:
    """落助手页 assistant 消息（返回前端可直接上屏的载荷）。"""
    from ai.services.assistant.ai_chat import ensure_conversation, message_payload, persist_message

    if conversation is None:
        conversation = ensure_conversation(user, "action", None)
    row = persist_message(
        user, "action", "assistant", content=content, reasoning=reasoning, extra=extra, conversation=conversation
    )
    return message_payload(row)


def persist_action_error_message(user: Any, detail: str, conversation: Any = None) -> dict[str, Any]:
    """落助手页 system 错误消息（返回前端可直接上屏的载荷）。"""
    from ai.services.assistant.ai_chat import ensure_conversation, system_error_message

    if conversation is None:
        conversation = ensure_conversation(user, "action", None)
    return system_error_message(user, "action", detail, conversation=conversation)


@dataclass
class ActionOutcome:
    """执行编排结果：``data`` 非空为成功；``approval_response`` 非空为 412 拦截响应。"""

    detail: Any = None
    data: dict[str, Any] | None = None
    approval_response: Any = None


def execute_gate() -> str | None:
    """执行链路前置门禁：AI 动作灰度 → 助手可用（返回拒绝文案或 None）。"""
    from ai.services.actions.ai_actions import ai_action_enabled
    from ai.services.assistant.ai import is_enabled

    if not ai_action_enabled():
        return str(_("AI actions are not enabled"))
    if not is_enabled():
        return str(_("AI assistant is not enabled or configured"))
    return None


def _failure_persister(user: Any, conversation_ref: list[Any], assistant_console: bool) -> Any:
    """失败落库回调工厂：助手页来源落对话流（聊天室来源由 ChatMessage 承载）。

    ``conversation_ref`` 是单元素持有者：首次真正落库时才确保会话存在，
    被门禁拒绝且无需持久化的请求不会留下空会话。
    """
    from ai.services.assistant.ai_chat import ensure_conversation, system_error_message

    def persist_failure(detail: str) -> None:
        if assistant_console:
            conversation_ref[0] = ensure_conversation(user, "action", conversation_ref[0])
            system_error_message(user, "action", detail, conversation=conversation_ref[0])

    return persist_failure


def _force_flag(payload: dict[str, Any]) -> bool:
    """执行请求的 force 通道：兼容表单字符串，非法值给 400 而非静默按 False。"""
    try:
        return parse_bool(payload.get("force", False))
    except ValueError:
        raise DjangoValidationError(_("Invalid boolean value")) from None


def _resolve_action(
    user: Any, action_key: str, params: dict[str, Any], persist_failure: Any
) -> tuple[Any, dict[str, Any], str | None]:
    """动作解析与三重校验（可用性 / 权限 / 参数），失败返回可读 detail。"""
    from ai.services.actions.ai_actions import audit_ai_action, get_action

    # 传 user：mcp.* 动态动作按当前用户现查（无 user 的解析不到动态 key）
    spec = get_action(action_key, user)
    if spec is None:
        audit_ai_action(user, action_key, params, False, str(_("Unknown action")))
        return None, {}, str(_("Unknown action"))
    if not spec.available(user):
        detail = str(_("The action is not available: {}").format(str(spec.label)))
    elif not spec.has_permission(user):
        detail = str(_("You do not have permission to perform the action: {}").format(str(spec.label)))
    else:
        clean, error = spec.validate(user, params)
        if not error:
            return spec, clean, None
        detail = error
    audit_ai_action(user, action_key, params, False, detail)
    persist_failure(detail)
    return None, {}, detail


def _approval_gate(request: Any) -> Any:
    """审批协议门：需要审批的动作按 412 一次性令牌协议拦截（放行返回 None）。"""
    from approval.services.approval import (
        APPROVAL_HEADER,
        APPROVAL_QUERY_PARAM,
        consume_approval,
        create_approval,
        find_active_pending,
        get_request_params,
        pending_response,
    )

    token = request.headers.get(APPROVAL_HEADER) or request.query_params.get(APPROVAL_QUERY_PARAM)
    if token:
        return consume_approval(request, token)
    approval = find_active_pending(request.user, request.method, request.path, get_request_params(request))
    if approval is None:
        # module 显式命名：审批中心里可直接识别来源（视图 docstring 与动作无关）
        approval = create_approval(None, request, module=str(_("AI action"))[:64])
    return pending_response(approval)


def push_action_result(room_id: Any, user: Any, result: dict[str, Any]) -> None:
    """把执行结果落成 AI 房间的 system 消息并广播（跨端可见、刷新可追溯）。"""
    if not room_id:
        return
    try:
        from message import chat as chat_service
        from message.models import ChatMessage, ChatRoom
        from message.ws.utils import push_room_event

        room = chat_service.accessible_room(room_id, user)
        if room.room_type != ChatRoom.RoomType.AI:
            return
        detail = str(result.get("detail") or "")
        message, __ = chat_service.create_message(
            room,
            None,
            str(_("Action executed: {}").format(detail))[:2000],
            message_type=ChatMessage.MessageType.SYSTEM,
            extra={"mode": "action", "action_result": result.get("data") or {}},
        )
        push_room_event(room, chat_service.message_payload(message, room=room))
    except Exception:  # noqa: BLE001 结果回写失败不影响执行结果本身
        logger.warning("push ai action result failed", exc_info=True)


def execute_confirmed_action(request: Any, payload: dict[str, Any], conversation: Any = None) -> ActionOutcome:
    """执行用户已确认的动作草稿（配额 → 校验 → 审批 → 幂等执行 → 审计 → 落库）。"""
    from functools import partial

    from ai.services.actions.ai_actions import audit_ai_action, execute_action
    from ai.services.assistant.ai_guard import guard_summary
    from ai.services.assistant.ai_idempotency import execute_idempotent
    from ai.services.assistant.ai_usage import quota_error
    from common.core.oplog_recorder import desensitize_payload

    user = request.user
    assistant_console = not payload.get("room_id")
    action_key = str(payload.get("action") or "").strip()
    params = payload.get("params")
    params = params if isinstance(params, dict) else {}
    persist_failure = _failure_persister(user, [conversation], assistant_console)
    # 写类动作配额 fail-closed：审批前置直接拒绝，不产生半执行
    quota = quota_error(user, "action")
    if quota:
        audit_ai_action(user, action_key, params, False, quota, {"quota": True})
        persist_failure(quota)
        return ActionOutcome(detail=quota)

    spec, clean, detail = _resolve_action(user, action_key, params, persist_failure)
    if detail is not None:
        return ActionOutcome(detail=detail)

    if spec.requires_approval(user, clean):
        approval_response = _approval_gate(request)
        if approval_response is not None:
            audit_ai_action(user, action_key, clean, False, str(_("Waiting for approval")))
            persist_failure(str(_("Waiting for approval")))
            return ActionOutcome(detail=str(_("Waiting for approval")), approval_response=approval_response)

    # 幂等：同一意图（用户 + 动作 + 规范化参数）在 TTL 内重复提交返回首次结果，force=true 为显式重发通道
    try:
        force = _force_flag(payload)
    except DjangoValidationError as exc:
        return ActionOutcome(detail="; ".join(exc.messages))
    result = execute_idempotent(
        user,
        action_key,
        clean,
        partial(execute_action, request=request),
        force=force,
    )
    audit_ai_action(
        user,
        action_key,
        clean,
        bool(result.get("ok")),
        str(result.get("detail") or ""),
        {
            "result": desensitize_payload(result.get("data") or {}),
            "guard": guard_summary(prompt=action_key),
            "draft_id": result.get("draft_id"),
            "deduplicated": bool(result.get("deduplicated")),
        },
    )
    if not result.get("ok"):
        detail = str(result.get("detail") or _("Action failed"))
        persist_failure(detail)
        return ActionOutcome(detail=detail)
    if not result.get("deduplicated"):
        push_action_result(payload.get("room_id"), user, result)
    message_row = {}
    if assistant_console:
        message_row = persist_action_message(
            user,
            str(result.get("detail") or _("Operation successful")),
            {"action_result": result.get("data") or {}},
            conversation=conversation,
        )
    return ActionOutcome(
        detail=result.get("detail"),
        data={
            **(result.get("data") or {}),
            "message": message_row,
            # 幂等可见性：命中重复时前端提示「相同操作在 10 分钟内已执行」，用户可携 force=true 显式重发
            "deduplicated": bool(result.get("deduplicated")),
            "draft_id": result.get("draft_id") or "",
        },
    )
