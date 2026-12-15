#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手会话/消息管理动作（mixin：仅行数门禁，URL 与权限点不变）。

- conversations：会话列表 / 新建或重命名 / 删除（含消息级联）；
- messages：单条删除与会话截断（编辑重发 / 替换式重新生成共用截断语义）；
- feedback：回答点赞/点踩/取消（质量观测落库）；
- source：引用原文回查（按 path + chunk_index 取知识块全文）。

实现细节收敛在 ``ai/services/assistant/ai_chat.py``：本层只做参数读取与
错误归一（ValidationError → 可读 1001）。
"""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action

from ai.views.payload import request_payload
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema


class AiAssistantChatMixin:
    """助手页会话与消息管理（由 AiAssistantViewSet 组合）。"""

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get", "post", "delete"], detail=False, url_path="conversations")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def conversations(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """助手会话列表

        GET 列表 / POST 新建或重命名 / DELETE 删除

        - GET：按入口返回当前用户的会话（活跃倒序，含消息数）；
        - POST：``{feature, id?, title?}``——带 id 为重命名，不带为新建；
        - DELETE：``?id=`` 删除会话及其消息（级联）。
        """
        from ai.services.assistant.ai_chat import (
            create_or_rename_conversation,
            delete_conversation,
            list_conversations,
        )

        if request.method == "GET":
            return ApiResponse(data={"results": list_conversations(request.user, request.query_params.get("feature"))})
        if request.method == "DELETE":
            conversation_id = str(request.query_params.get("id") or "").strip()
            if not conversation_id:
                return ApiResponse(code=1001, detail=_("Conversation id is required"))
            if not delete_conversation(request.user, conversation_id):
                return ApiResponse(code=1001, detail=_("Conversation not found"))
            return ApiResponse(data={"deleted": True})
        payload = request_payload(request)
        try:
            result = create_or_rename_conversation(
                request.user,
                payload.get("feature"),
                conversation_id=payload.get("id") or None,
                title=payload.get("title"),
            )
        except DjangoValidationError as exc:
            return ApiResponse(code=1001, detail="; ".join(exc.messages))
        return ApiResponse(data=result)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["delete"], detail=False, url_path="messages")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def messages(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除对话消息

        单条删除（``?id=``）或会话截断（``?conversation_id=&from_id=``，删除该条及之后）

        编辑重发与替换式重新生成共用截断语义；只作用于当前用户的消息。
        """
        from ai.services.assistant.ai_chat import delete_message, truncate_messages

        message_id = request.query_params.get("id")
        if message_id:
            if not delete_message(request.user, message_id):
                return ApiResponse(code=1001, detail=_("Message not found"))
            return ApiResponse(data={"deleted": 1})
        conversation_id = request.query_params.get("conversation_id")
        from_id = request.query_params.get("from_id")
        if conversation_id and from_id:
            deleted = truncate_messages(request.user, conversation_id, from_id)
            return ApiResponse(data={"deleted": deleted})
        return ApiResponse(code=1001, detail=_("Invalid message reference"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="feedback")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def feedback(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """回答反馈

        对 assistant 消息点赞/点踩/取消（up/down/空），落库供质量观测
        """
        from ai.services.assistant.ai_chat import set_feedback

        payload = request_payload(request)
        try:
            message = set_feedback(request.user, payload.get("message_id"), payload.get("value"))
        except DjangoValidationError as exc:
            return ApiResponse(code=1001, detail="; ".join(exc.messages))
        return ApiResponse(data=message)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="source")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def source(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """引用原文

        按知识块路径与序号返回引用块全文（消息出处点击溯源）

        出处载荷只携带 path/chunk_index（消息契约不变），点击时按需回查；
        可见域与检索同一口径（``_visible_documents``）：他人私有上传与已停用
        文档不得按路径直读；块已随文档删除/重建更新时返回可读提示。
        """
        from ai.models.ai import AiKnowledgeChunk
        from ai.services.knowledge.ai_retrieval import _visible_documents

        path = str(request.query_params.get("path") or "").strip()
        try:
            chunk_index = int(request.query_params.get("chunk_index"))
        except (TypeError, ValueError):
            return ApiResponse(code=1001, detail=_("Invalid source reference"))
        if not path:
            return ApiResponse(code=1001, detail=_("Invalid source reference"))
        queryset = AiKnowledgeChunk.objects.filter(source_path=path, chunk_index=chunk_index)
        visible_documents = _visible_documents(request.user)
        if visible_documents is not None:
            queryset = queryset.filter(source_path__in=visible_documents.values("path"))
        chunk = queryset.first()
        if chunk is None:
            return ApiResponse(code=1001, detail=_("The referenced document has been removed or updated"))
        return ApiResponse(
            data={
                "title": chunk.title,
                "path": chunk.source_path,
                "chunk_index": chunk.chunk_index,
                "content": chunk.content,
            }
        )
