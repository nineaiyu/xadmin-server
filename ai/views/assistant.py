#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手视图：状态 + 对话历史 + 工具目录，并组合各域 action mixin。

按视图职责拆分（仅行数门禁，URL、权限点与 docstring 首行/菜单标题不变）：

- ``assistant_settings.py``：配置类视图（Setting 体系，POST create = 连接测试）；
- ``assistant_docs.py``：文档问答（ask / ask_stream，含流式收尾）；
- 本文件：助手主视图 + status / history / tools 三个只读动作；
- ``assistant_chat.py`` / ``nl_query.py`` / ``actions.py`` / ``observability.py``：
  会话消息、NL 查数、受限动作、观测用量（均为 mixin，与主视图组合）；
- 本模块再导出 ``AiAssistantSettingViewSet``，既有 ``from ai.views.assistant import ...``
  调用面保持不变。
"""

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.viewsets import GenericViewSet

from ai.models.ai import AiKnowledgeChunk
from ai.views.actions import AiActionExecuteMixin
from ai.views.assistant_chat import AiAssistantChatMixin
from ai.views.assistant_docs import AiAssistantDocsMixin
from ai.views.assistant_settings import AiAssistantSettingViewSet
from ai.views.nl_query import AiNlQueryMixin
from ai.views.observability import AiObservabilityMixin
from common.core.response import ApiResponse
from common.core.throttle import AiThrottleMixin
from common.drf.renders import SseRendererMixin
from common.swagger.utils import get_default_response_schema

__all__ = ["AiAssistantSettingViewSet", "AiAssistantViewSet"]


class AiAssistantViewSet(
    AiAssistantChatMixin,
    AiAssistantDocsMixin,
    AiThrottleMixin,
    AiNlQueryMixin,
    AiActionExecuteMixin,
    AiObservabilityMixin,
    SseRendererMixin,
    GenericViewSet,
):
    """AI 助手。

    actions：status/history/tools（本文件）+ ask/ask_stream（assistant_docs.py mixin）
    + conversations/messages/feedback/source（assistant_chat.py mixin）
    + nl-query/*（nl_query.py mixin）+ action/execute（actions.py mixin），
    组合后 URL 与权限点不变。
    SSE 协商与响应装配走公共件（SseRendererMixin / sse_response）。
    """

    queryset = AiKnowledgeChunk.objects.none()

    #: 需要 SSE 协商的流式 action（三入口各自的流式端点）
    sse_actions = ("ask_stream", "nl_interpret_stream", "action_interpret_stream")

    #: LLM 调用类 action（问答 / NL 查数 / 受限动作）：按用户限流，状态与历史等只读动作不限
    ai_chat_actions = (
        "ask",
        "ask_stream",
        "nl_interpret",
        "nl_interpret_stream",
        "nl_run",
        "action_interpret_stream",
        "action_execute",
    )

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="status")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def status(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """助手状态

        开关/配置/知识库规模/动作可用性（前端渲染未配置引导与 /do 提示）
        """
        from ai.services.actions.ai_actions import ai_action_enabled, available_actions
        from ai.services.assistant.ai_config import assistant_availability

        last_synced = AiKnowledgeChunk.objects.order_by("-synced_at").values_list("synced_at", flat=True).first()
        enabled, configured = assistant_availability()
        action_ready = ai_action_enabled() and enabled
        return ApiResponse(
            data={
                "enabled": enabled,
                "configured": configured,
                "chunks": AiKnowledgeChunk.objects.count(),
                "synced_at": last_synced.isoformat() if last_synced else "",
                "action_enabled": action_ready,
                "actions": [{"key": spec.key, "label": str(spec.label)} for spec in available_actions(request.user)]
                if action_ready
                else [],
            }
        )

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get", "delete"], detail=False, url_path="history")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def history(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """助手页对话历史

        按会话（feature + conversation_id）分页，只返回当前用户自己的消息流

        契约：时间正序返回最近一页，``has_more`` 为真时用 ``before_id=最早一条 id``
        继续向上翻页（与聊天室历史同口径）；不传 conversation_id 时按入口
        全量（兼容存量调用与「历史对话」迁移数据）。

        DELETE 为清空：删除指定会话（或该入口全部）的消息，只作用于当前用户，
        返回删除条数。
        """
        from ai.services.assistant.ai_chat import clear_history, load_history

        conversation_id = request.query_params.get("conversation_id") or None
        if request.method == "DELETE":
            deleted = clear_history(request.user, request.query_params.get("feature"), conversation_id=conversation_id)
            return ApiResponse(data={"deleted": deleted})
        data = load_history(
            request.user,
            request.query_params.get("feature"),
            before_id=request.query_params.get("before_id"),
            limit=request.query_params.get("limit"),
            conversation_id=conversation_id,
        )
        return ApiResponse(data=data)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="tools")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def tools(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """统一工具目录

        MCP tools/list 等价的标准化描述

        输出当前用户**有权执行**的全部系统动作（白名单注册表），每条包含
        ``name / description / inputSchema``（JSON Schema）；LLM 的 function
        calling、外部 MCP 客户端或二开脚本可共用这一份目录——机制说明见
        ``ai/services/actions/ai_actions.py`` 的模块注释（新增能力 = 加一条声明）。
        """
        from ai.services.actions.ai_actions import ai_action_enabled
        from ai.services.actions.ai_tool_catalog import tool_catalog

        enabled = ai_action_enabled()
        return ApiResponse(
            data={
                "action_enabled": enabled,
                "tools": tool_catalog(request.user) if enabled else [],
            }
        )
