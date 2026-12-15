#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""受限动作草稿流式编排（SSE：meta → reasoning* → delta* → done | error）。

视图层只留门禁拒绝、会话解析与 SSE 包装，草稿生成的业务主体归位到本模块：

- 同步段（:func:`prepare_draft_stream`）：落本轮用户消息、配额检查、双轨选择
  （原生 function calling / prompt-JSON）、meta 载荷预构建——异步段禁止裸 DB 访问；
- 异步段（:func:`draft_stream_events_async`）：增量帧实时上屏 → 结果校验 →
  审计 + 对话流落库 → done / error 收口。

事件序、载荷字段与异常文案与下沉前逐字一致；流内失败一律转 error 帧，
避免 ASGI 直接断流（客户端只看到连接被截断）。
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _

from ai.services.actions.execution import persist_action_error_message, persist_action_message
from common.utils import get_logger
from integrations.sdk.ai.chat import AiSdkError

logger = get_logger(__name__)


@dataclass(frozen=True)
class DraftStreamContext:
    """草稿流式的同步段上下文（meta 载荷、配额、轨道选择均在进入异步段前定型）。"""

    text: str
    guard: dict[str, Any]
    conversation: Any
    user_payload: dict[str, Any]
    quota_hit: str
    use_native: bool


def draft_gate(text: str) -> str | None:
    """草稿链路前置门禁：动作灰度 → 助手可用 → 提问非空（返回拒绝文案或 None）。"""
    from ai.services.actions.ai_actions import ai_action_enabled
    from ai.services.assistant.ai import is_enabled as ai_enabled_check

    if not ai_action_enabled():
        return str(_("AI actions are not enabled"))
    if not ai_enabled_check():
        return str(_("AI assistant is not enabled or configured"))
    if not text:
        return str(_("The request cannot be empty"))
    return None


def prepare_draft_stream(user: Any, text: str, conversation: Any = None) -> DraftStreamContext:
    """同步段准备：落本轮用户消息，取护栏摘要 / 配额 / 轨道选择并预构建 meta 载荷。"""
    from ai.services.assistant.ai import native_tools_enabled
    from ai.services.assistant.ai_chat import message_payload, persist_message
    from ai.services.assistant.ai_guard import guard_summary
    from ai.services.assistant.ai_usage import quota_error

    guard = guard_summary(prompt=text)
    user_row = persist_message(user, "action", "user", content=text, conversation=conversation)
    quota_hit = quota_error(user, "action")
    use_native = native_tools_enabled()
    return DraftStreamContext(
        text=text,
        guard=guard,
        conversation=conversation,
        user_payload=message_payload(user_row),
        quota_hit=quota_hit,
        use_native=use_native,
    )


async def _track_frames(
    source: Any, chunks: list[Any], reasoning_chunks: list[Any], holder: dict[str, Any]
) -> AsyncIterator[dict[str, Any]]:
    """把服务层异步事件流转换为 SSE 帧，结果写入 ``holder["result"]``。

    原生轨道通常没有正文增量：done 前补一条草稿摘要，避免界面空等。
    """
    from ai.services.actions.ai_actions import draft_summary

    async for item in source:
        kind = item.get("type")
        if kind == "reasoning":
            reasoning_chunks.append(item["text"])
            yield {"event": "reasoning", "data": {"delta": item["text"]}}
        elif kind == "content":
            chunks.append(item["text"])
            yield {"event": "delta", "data": {"delta": item["text"]}}
        elif kind == "result":
            holder["result"] = item.get("result") or {}
    result = holder.get("result") or {}
    if result.get("kind") == "draft" and not chunks:
        yield {
            "event": "delta",
            "data": {"delta": draft_summary(result.get("drafts") or [result.get("draft")])},
        }


def _error_frame(
    user: Any, detail: str, guard: Any, chunks: list[Any], reasoning_chunks: list[Any], conversation: Any = None
) -> dict[str, Any]:
    """流内失败统一收口：审计 + 部分产出落助手页，返回 error 帧。"""
    from ai.services.actions.ai_actions import audit_ai_action

    audit_ai_action(user, "", {}, False, detail, {"guard": guard})
    reasoning = "".join(reasoning_chunks)
    if chunks or reasoning:
        payload = persist_action_message(user, detail, {"partial": detail}, reasoning, conversation=conversation)
    else:
        payload = persist_action_error_message(user, detail, conversation=conversation)
    return {"event": "error", "data": {"detail": detail, "message": payload}}


def _done_frame(user: Any, result: dict[str, Any], reasoning: str, conversation: Any = None) -> dict[str, Any]:
    """成功收口：message 澄清按普通 AI 气泡，draft 渲染确认卡片（多动作兼容旧字段）。"""
    from ai.services.assistant.ai_chat import message_payload, persist_message

    if result["kind"] == "message":
        # 模型澄清/不可执行：按普通 AI 气泡渲染（不落草稿）
        row = persist_message(
            user, "action", "assistant", content=result["message"], reasoning=reasoning, conversation=conversation
        )
        return {"event": "done", "data": {"kind": "message", "message": message_payload(row)}}
    drafts = result.get("drafts") or [result["draft"]]
    # 多动作串联：action_drafts/drafts 供前端逐项渲染确认卡片；
    # action_draft/draft 恒为首个草稿（兼容旧渲染/旧前端）
    row = persist_message(
        user,
        "action",
        "assistant",
        content=drafts[0]["summary"] if len(drafts) == 1 else " → ".join(d["summary"] for d in drafts),
        reasoning=reasoning,
        extra={"action_drafts": drafts, "action_draft": drafts[0]},
        conversation=conversation,
    )
    return {
        "event": "done",
        "data": {
            "kind": "draft",
            "draft": drafts[0],
            "drafts": drafts,
            "message": message_payload(row),
        },
    }


async def draft_stream_events_async(user: Any, ctx: DraftStreamContext) -> AsyncIterator[dict[str, Any]]:
    """草稿流式事件流：meta → reasoning* → delta* → done | error。"""
    from asgiref.sync import sync_to_async

    from ai.services.actions.ai_draft_tools import (
        native_draft_result_stream_async,
        prompt_draft_result_stream_async,
    )

    yield {"event": "meta", "data": {"message": ctx.text, "user_message": ctx.user_payload}}
    chunks: list[Any] = []
    reasoning_chunks: list[Any] = []
    holder: dict[str, Any] = {}
    try:
        if ctx.quota_hit:
            raise DjangoValidationError(ctx.quota_hit)
        if ctx.use_native:
            logger.info("ai action draft track: native (user=%s)", user.pk)
            source = native_draft_result_stream_async(user, ctx.text)
        else:
            # 双轨对照日志：便于按档案/模型统计两条轨道的成功率
            logger.info("ai action draft track: prompt (user=%s)", user.pk)
            source = prompt_draft_result_stream_async(user, ctx.text)
        async for frame in _track_frames(source, chunks, reasoning_chunks, holder):
            yield frame
        result = holder.get("result") or {}
        if not result:
            raise DjangoValidationError(_("The model did not return an actionable request"))
    except DjangoValidationError as exc:
        detail = "; ".join(getattr(exc, "messages", None) or [str(exc)])
        yield await sync_to_async(_error_frame)(user, detail, ctx.guard, chunks, reasoning_chunks, ctx.conversation)
        return
    except AiSdkError as exc:
        from ai.services.assistant.ai import readable_ai_error

        yield await sync_to_async(_error_frame)(
            user, readable_ai_error(exc), ctx.guard, chunks, reasoning_chunks, ctx.conversation
        )
        return
    except Exception:  # noqa: BLE001 流内未知异常兜底：转 error 帧，避免 ASGI 直接断流
        # 典型场景：模型返回了未预期的结构（客户端只看到连接被截断）。异常细节只进日志。
        logger.exception("ai action draft stream failed")
        yield await sync_to_async(_error_frame)(
            user,
            str(_("AI service is temporarily unavailable")),
            ctx.guard,
            chunks,
            reasoning_chunks,
            ctx.conversation,
        )
        return

    yield await sync_to_async(_done_frame)(user, result, "".join(reasoning_chunks), ctx.conversation)
