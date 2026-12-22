#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手受限动作 action（ViewSet mixin：与 assistant.py 的 AiAssistantViewSet 组合）。

两条链路：
- 草稿生成：聊天室 `/do`（message/ai.py，非流式）与助手页 `action/interpret/stream`
  （本文件，SSE 思考 + 结构化草稿），共用 ai/services/actions/ai_actions.py 的注册表与校验；
- 执行：`action/execute`（用户确认后），白名单 + 参数重校验 + 权限双门 + 审批协议 + 审计。

业务主体已下沉 ai/services/actions/ 的 execution.py（执行编排）与 interpret.py
（草稿流式编排），本文件只留请求参数解析、门禁拒绝与响应封装；
URL 路径 / 权限点 / 行为与下沉前完全一致。
对话持久化：助手页来源（未携带 room_id）的草稿与执行结果落 AiChatMessage；
聊天室来源由 ChatMessage 承载（room 内消息 + 结果回写），不重复落库。
"""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action

from ai.services.actions.execution import execute_confirmed_action, execute_gate
from ai.services.actions.interpret import draft_gate, draft_stream_events_async, prepare_draft_stream
from ai.views.payload import request_payload
from common.core.response import ApiResponse
from common.drf.renders import sse_response_async
from common.swagger.utils import get_default_response_schema


def _resolve_action_conversation(request: Any, *, create: bool = True) -> tuple[Any, Any]:
    """助手页来源解析目标会话：返回 (conversation, error_response)。"""
    from ai.services.assistant.ai_chat import resolve_conversation

    data = request_payload(request)
    try:
        conversation_id = data.get("conversation_id")
        return resolve_conversation(request.user, "action", conversation_id, create=create), None
    except DjangoValidationError as exc:
        return None, ApiResponse(code=1001, detail="; ".join(exc.messages), content_type="application/json")


class AiActionExecuteMixin:
    """受限动作：草稿生成（流式）+ 执行（白名单 + 参数重校验 + 权限双门 + 审批协议 + 审计）。"""

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="action/interpret/stream")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def action_interpret_stream(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """指令执行草稿

        SSE：事件序 meta → reasoning* → delta* → done | error

        LLM 只产出草稿（白名单动作 + 服务端校验后的规范化参数），**不执行**；
        done 载荷 ``{kind: "draft"|"message", drafts?, message}``——drafts 渲染确认卡片，
        用户确认后走 `action/execute`。门禁（灰度关闭/未配置/空请求）在响应头前
        返回 JSON 1001，与助手页其他流式端点同口径。
        """
        text = str(request_payload(request).get("message") or "").strip()
        detail = draft_gate(text)
        if detail:
            return ApiResponse(code=1001, detail=detail, content_type="application/json")
        conversation, error = _resolve_action_conversation(request)
        if error:
            return error
        return sse_response_async(
            draft_stream_events_async(request.user, prepare_draft_stream(request.user, text, conversation))
        )

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="action/execute")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def action_execute(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """执行已确认的动作草稿

        白名单 + 参数重校验（不信任前端回传）+ 权限双门 + 审批协议 + 审计

        审批口径：动作声明需要审批（如需审批的动态表单）时复用 412 协议——
        首次确认建 PENDING 单并返回 412；审批通过后前端原样重发（指纹一致）
        由拦截器携带 X-Approval-Id，消费成功才真正执行。
        """
        detail = execute_gate()
        if detail:
            return ApiResponse(code=1001, detail=detail)
        payload = request_payload(request)
        if not payload.get("room_id"):
            conversation, error = _resolve_action_conversation(request, create=False)
            if error:
                return error
        else:
            conversation = None
        outcome = execute_confirmed_action(request, payload, conversation)
        if outcome.approval_response is not None:
            return outcome.approval_response
        if outcome.data is None:
            return ApiResponse(code=1001, detail=outcome.detail)
        return ApiResponse(data=outcome.data, detail=outcome.detail)
