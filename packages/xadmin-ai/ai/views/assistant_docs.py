#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手文档问答动作（ViewSet mixin：仅行数门禁，URL / 权限点 / 行为不变）。

- ask：非流式问答（引用文档出处；未启用/未配置/无命中/LLM 失败均转可读 1001）；
- ask_stream：SSE 流式问答（meta → reasoning* → delta* → done | error）；
- 对话持久化口径与历史端点一致（user 消息 + assistant/system 消息），实现收口在
  ``ai/services/assistant/ai_chat.py``；本层只做请求解析、门禁与响应装配。
"""

import asyncio
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action

from ai.services.assistant.ai import ask
from ai.views.payload import request_payload
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema


def _docs_question_and_conversation(request: Any) -> tuple[str, Any]:
    """文档问答入口的请求体解析：提问文本 + 目标会话（非对象请求体按空体处理）。

    请求体是 JSON 数组等非对象形态时 ``request.data.get`` 会抛 AttributeError
    （变成 500），这里统一按空体处理，交给原有的门禁给可读拒绝。
    """
    from ai.services.assistant.ai_chat import resolve_conversation

    data = request_payload(request)
    return str(data.get("question") or ""), resolve_conversation(request.user, "docs", data.get("conversation_id"))


class AiAssistantDocsMixin:
    """文档问答 action（self 由组合它的 ViewSet 提供）。"""

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="ask")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def ask(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """文档问答

        非流式：回答引用文档出处；未启用/未配置/无命中/LLM 失败均转可读文案

        对话持久化与流式端点同口径（user 消息 + assistant/system 消息）。
        """
        from ai.services.actions.ai_actions import audit_ai_ask
        from ai.services.assistant.ai_chat import message_payload, persist_message, system_error_message
        from ai.services.assistant.ai_usage import quota_error

        try:
            question, conversation = _docs_question_and_conversation(request)
        except DjangoValidationError as exc:
            return ApiResponse(code=1001, detail="; ".join(exc.messages))
        quota = quota_error(request.user, "docs")
        if quota:
            audit_ai_ask(request.user, question, ok=False, detail=quota)
            persist_message(request.user, "docs", "user", content=question, conversation=conversation)
            system_error_message(request.user, "docs", quota, conversation=conversation)
            return ApiResponse(code=1001, detail=quota)
        try:
            result = ask(question, user=request.user, conversation_id=conversation.pk)
        except DjangoValidationError as exc:
            detail = "; ".join(exc.messages)
            audit_ai_ask(request.user, question, ok=False, detail=detail)
            persist_message(request.user, "docs", "user", content=question, conversation=conversation)
            system_error_message(request.user, "docs", detail, conversation=conversation)
            return ApiResponse(code=1001, detail=detail)
        usage = result.pop("_usage", None)
        guard = result.pop("_guard", None)
        audit_ai_ask(request.user, question, ok=True, usage=usage, guard=guard)
        persist_message(request.user, "docs", "user", content=question, conversation=conversation)
        row = persist_message(
            request.user,
            "docs",
            "assistant",
            content=result.get("answer") or "",
            extra={"sources": result.get("sources") or []},
            conversation=conversation,
        )
        return ApiResponse(data={**result, "message": message_payload(row)})

    @staticmethod
    def _ask_stream_finishers(
        user: Any, question: str, content_chunks: list[Any], reasoning_chunks: list[Any], conversation: Any = None
    ) -> Any:
        """流式收尾三件套（done / error / interrupted）：DB 写经 sync_to_async 保线程本地连接语义。"""
        from asgiref.sync import sync_to_async

        from ai.services.actions.ai_actions import audit_ai_ask
        from ai.services.assistant.ai_chat import message_payload, persist_message, system_error_message

        @sync_to_async
        def _finish_done(item: Any) -> Any:
            audit_ai_ask(user, question, ok=True, guard=item.get("guard"))
            row = persist_message(
                user,
                "docs",
                "assistant",
                content=item["answer"],
                reasoning="".join(reasoning_chunks),
                extra={"sources": item["sources"]},
                conversation=conversation,
            )
            return message_payload(row)

        @sync_to_async
        def _finish_error(detail: Any) -> Any:
            audit_ai_ask(user, question, ok=False, detail=detail)
            if content_chunks or reasoning_chunks:
                # 已有增量后中断：保留部分内容（与前端「已到达增量保留」一致）
                row = persist_message(
                    user,
                    "docs",
                    "assistant",
                    content="".join(content_chunks) or detail,
                    reasoning="".join(reasoning_chunks),
                    extra={"partial": detail},
                    conversation=conversation,
                )
                return {"detail": detail, "message": message_payload(row)}
            return {"detail": detail, "message": system_error_message(user, "docs", detail, conversation=conversation)}

        @sync_to_async
        def _finish_interrupted() -> Any:
            """客户端中途断开（刷新/离开页）的收尾：按「已到达增量保留」口径落部分回答。

            无增量（还在思考/未首帧）不落任何行——此时历史里只有本轮提问，与流前
            断开语义一致。尽力而为：清理期再次被取消则放弃保留。
            """
            if not content_chunks and not reasoning_chunks:
                return None
            row = persist_message(
                user,
                "docs",
                "assistant",
                content="".join(content_chunks),
                reasoning="".join(reasoning_chunks),
                extra={"partial": str(_("Answer stream interrupted; partial content retained"))},
                conversation=conversation,
            )
            return message_payload(row)

        return _finish_done, _finish_error, _finish_interrupted

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="ask/stream")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def ask_stream(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """文档问答流式

        SSE：事件序 meta → reasoning* → delta* → done | error

        与 `ask` 同口径：门禁/校验错误在响应头发出前返回 JSON 1001（前端按普通
        接口错误提示）；流内失败（LLM 中断/只有思考）转 error 事件（头已发出，
        无法再改状态码）。事件载荷：reasoning/delta 为 `{"delta": "..."}`，
        done 为 `{"answer", "sources"}`。

        **异步事件源**：LLM 增量经 ``AsyncChatCompletionsClient`` 在事件循环内 await（帧组装零线程占用，
        数百并发流不再受线程池上限约束）；流内 DB 写（审计/落库）经 ``sync_to_async`` 保持线程本地连接语义。
        """
        from ai.services.actions.ai_actions import audit_ai_ask
        from ai.services.assistant.ai import prepare_ask
        from ai.services.assistant.ai_async import ask_stream_async as ai_ask_stream_async
        from ai.services.assistant.ai_chat import message_payload, persist_message, system_error_message
        from ai.services.assistant.ai_usage import quota_error
        from common.drf.renders import sse_response_async

        try:
            question, conversation = _docs_question_and_conversation(request)
        except DjangoValidationError as exc:
            return ApiResponse(code=1001, detail="; ".join(exc.messages), content_type="application/json")
        quota = quota_error(request.user, "docs")
        if quota:
            audit_ai_ask(request.user, question, ok=False, detail=quota)
            # 与非流式 ask 同口径：配额拒绝也落本轮提问 + 系统错误消息（刷新后历史可续看）
            persist_message(request.user, "docs", "user", content=question, conversation=conversation)
            system_error_message(request.user, "docs", quota, conversation=conversation)
            return ApiResponse(code=1001, detail=quota, content_type="application/json")
        try:
            messages, sources, injection_hits = prepare_ask(
                question, user=request.user, conversation_id=conversation.pk
            )
        except DjangoValidationError as exc:
            detail = "; ".join(exc.messages)
            audit_ai_ask(request.user, question, ok=False, detail=detail)
            # 与非流式 ask 同口径：校验失败也落本轮提问 + 系统错误消息（刷新后历史可续看）
            persist_message(request.user, "docs", "user", content=question, conversation=conversation)
            system_error_message(request.user, "docs", detail, conversation=conversation)
            return ApiResponse(code=1001, detail=detail, content_type="application/json")

        # 校验通过即落用户消息：即使流中断，刷新后也能看到本轮提问
        user_row = persist_message(request.user, "docs", "user", content=question, conversation=conversation)

        content_chunks: list[Any] = []
        reasoning_chunks: list[Any] = []

        _finish_done, _finish_error, _finish_interrupted = self._ask_stream_finishers(
            request.user, question, content_chunks, reasoning_chunks, conversation
        )

        # meta 载荷在同步段预构建（message_payload 可能触发 FK 懒加载，异步段禁止 DB 访问）
        user_payload = message_payload(user_row)

        async def events() -> Any:
            yield {"event": "meta", "data": {"question": question, "user_message": user_payload}}
            try:
                async for item in ai_ask_stream_async(
                    messages, sources, user=request.user, injection_hits=injection_hits
                ):
                    kind = item.get("type")
                    if kind == "reasoning":
                        reasoning_chunks.append(item["text"])
                        yield {"event": "reasoning", "data": {"delta": item["text"]}}
                    elif kind == "content":
                        content_chunks.append(item["text"])
                        yield {"event": "delta", "data": {"delta": item["text"]}}
                    elif kind == "done":
                        payload_row = await _finish_done(item)
                        yield {
                            "event": "done",
                            "data": {
                                "answer": item["answer"],
                                "sources": item["sources"],
                                "message": payload_row,
                            },
                        }
            except DjangoValidationError as exc:
                detail = "; ".join(exc.messages)
                yield {"event": "error", "data": await _finish_error(detail)}
            except (GeneratorExit, asyncio.CancelledError):
                # 客户端断开使 done 帧不再到达（响应任务被取消/生成器被关闭）：
                # 此时正常收尾不执行，若不在此落库，刷新后本轮已上屏的回答会从
                # 历史中消失（E2E 文档问答用例实测踩中）。保留后原样上抛——
                # GeneratorExit 必须继续传播（不得再 yield），取消语义同理。
                try:
                    await _finish_interrupted()
                except asyncio.CancelledError:  # noqa: BLE001 清理期再次被取消：放弃保留
                    pass
                raise

        return sse_response_async(events())
