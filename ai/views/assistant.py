#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手视图：配置（Setting 体系）+ 状态 + 对话历史 + 工具目录 + 文档问答（含流式）。

- 配置视图与邮件/LDAP 同构：POST create = 连接测试（真实 ping LLM）；
- ask/status/history/tools 经菜单权限点门控（未授权 403）；问答链路不触生产数据；
- 对话持久化：三入口消息落 AiChatMessage（ai/services/assistant/ai_chat.py 收口），
  流式 done/error 载荷携带持久化消息（前端以服务端载荷为准，刷新可续看）；
- NL 查数与受限动作执行拆至同目录 mixin（nl_query.py / actions.py，仅行数门禁，
  URL 与权限点不变）。
"""

import asyncio
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.viewsets import GenericViewSet

from ai.models.ai import AiKnowledgeChunk
from ai.services.assistant.ai import ask, is_configured, is_enabled
from ai.views.actions import AiActionExecuteMixin
from ai.views.assistant_chat import AiAssistantChatMixin
from ai.views.nl_query import AiNlQueryMixin
from ai.views.observability import AiObservabilityMixin
from ai.views.payload import request_payload
from common.core.response import ApiResponse
from common.core.throttle import AiThrottleMixin
from common.drf.renders import SseRendererMixin
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from common.utils.outbound import OutboundBlocked, outbound_allowed_hosts, validate_outbound_config_url
from integrations.sdk.ai.chat import AiSdkError, ChatCompletionsClient
from settings.services import AiAssistantSettingSerializer, BaseSettingViewSet

logger = get_logger(__name__)


def _docs_question_and_conversation(request: Any) -> tuple[str, Any]:
    """文档问答入口的请求体解析：提问文本 + 目标会话（非对象请求体按空体处理）。

    请求体是 JSON 数组等非对象形态时 ``request.data.get`` 会抛 AttributeError
    （变成 500），这里统一按空体处理，交给原有的门禁给可读拒绝。
    """
    from ai.services.assistant.ai_chat import resolve_conversation

    data = request_payload(request)
    return str(data.get("question") or ""), resolve_conversation(request.user, "docs", data.get("conversation_id"))


class AiAssistantSettingViewSet(AiThrottleMixin, BaseSettingViewSet):
    """AI 助手配置与连接测试"""

    serializer_class = AiAssistantSettingSerializer
    category = "ai"

    #: 连接测试（create）会真实 ping LLM：按管理类重操作限流
    ai_admin_actions = ("create",)

    @staticmethod
    def _test_credentials(data: dict[str, Any]) -> dict[str, Any]:
        """连接测试凭据：表单值 → 激活档案 → Setting 逐项兜底。

        不直接走 ``ai_credentials()``（档案优先）：已有激活档案时表单值会被完全
        忽略——用户在配置页填了新地址点「测试连接」，实际测的却是档案，结果误导。
        未提交的字段仍按「档案 → Setting」兜底，保持部分填写可测。
        """
        from ai.services.assistant.ai import active_profile

        profile = active_profile()

        def pick(form_key: str, profile_attr: str) -> Any:
            value = data.get(form_key)
            if value not in (None, ""):
                return value
            if profile is not None:
                value = getattr(profile, profile_attr, None)
                if value not in (None, ""):
                    return value
            return getattr(settings, form_key, None)

        api_key = ""
        if data.get("AI_API_KEY"):
            api_key = str(data["AI_API_KEY"])
        elif profile is not None:
            api_key = profile.api_key_plain
        if not api_key:
            api_key = str(getattr(settings, "AI_API_KEY", "") or "")
        return {
            "base_url": pick("AI_BASE_URL", "base_url"),
            "api_key": api_key,
            "model": pick("AI_MODEL", "model"),
            "timeout": pick("AI_TIMEOUT", "timeout"),
            "max_retries": 0,
        }

    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """测试{cls}

        按表单当前值实际 ping 一次 LLM（表单缺省项按档案/Setting 兜底）
        """
        serializer = self.get_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        # 不用 dict(request.data)：表单/多值请求体（MultiValueDict）经 dict() 后标量会变成
        # 单元素列表，``str()`` 得到 "['https://…']"，连接测试被误判为非法地址
        creds = self._test_credentials(request.data)
        if not creds["base_url"]:
            return ApiResponse(code=1001, detail=_("Base URL is required"))
        if not (creds["api_key"] and creds["model"]):
            return ApiResponse(code=1001, detail=_("API Key and model are required"))
        # 出站守卫：解析后的 base_url（表单 / 档案 / Setting 兜底、含存量值）
        # 统一过私网拦截，与档案序列化器同口径——测试连接不得成为内网探测通道
        try:
            validate_outbound_config_url(
                str(creds["base_url"]),
                allowed_hosts=outbound_allowed_hosts(),
                scheme_message=_(
                    "Base URL must use https (http is allowed for loopback or OUTBOUND_ALLOWED_HOSTS targets)"
                ),
            )
        except OutboundBlocked as exc:
            return ApiResponse(code=1001, detail="; ".join(str(item) for item in exc.messages))
        try:
            client = ChatCompletionsClient(creds)
            client.chat([{"role": "user", "content": "ping"}])
        except AiSdkError as exc:
            logger.warning("AI connection test rejected: %s", exc)
            return ApiResponse(code=1002, detail=_("AI connection test failed, please check the configuration"))
        except Exception:  # noqa: BLE001 测试入口兜底
            # 异常原文可能含 SQL / 内部路径 / 连接串：只进日志，不回传客户端
            # （与 ai_api_actions 内部 dispatch 的兜底口径一致）
            logger.warning("AI connection test unexpected error", exc_info=True)
            return ApiResponse(code=1002, detail=_("AI connection test failed, please try again later"))
        # 回显模型原文可能被拒答/闲聊污染：结论固定可读文案（原始回复仅用于证明连通）
        return ApiResponse(detail=_("AI provider OK"))


class AiAssistantViewSet(
    AiAssistantChatMixin,
    AiThrottleMixin,
    AiNlQueryMixin,
    AiActionExecuteMixin,
    AiObservabilityMixin,
    SseRendererMixin,
    GenericViewSet,
):
    """AI 助手。

    actions：status/metrics/history/ask/ask_stream（本文件）+ conversations/messages/
    feedback/source（assistant_chat.py mixin）+ nl-query/*（nl_query.py mixin）
    + action/execute（actions.py mixin），组合后 URL 与权限点不变。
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

        last_synced = AiKnowledgeChunk.objects.order_by("-synced_at").values_list("synced_at", flat=True).first()
        action_ready = ai_action_enabled() and is_enabled()
        return ApiResponse(
            data={
                "enabled": is_enabled(),
                "configured": is_configured(),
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
