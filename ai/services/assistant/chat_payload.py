#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手对话载荷层：入参归一 + 消息 / 会话的前端契约序列化。

纯函数层（不查库、不写库），被 ``chat_persist``（落库侧）与 ``chat_conversation``
（读取侧）单向依赖：序列化契约只在 ``message_payload`` / ``conversation_payload``
收口，前端历史渲染与流式 done 载荷共用同一份结构，避免「本地拼装」与
「服务端存储」漂移。

- 与聊天室同口径：内容与思考都按上限截断落库（``MAX_CONTENT_STORED`` /
  ``MAX_REASONING_STORED``）；空内容的兜底文案由调用方负责（如「只有思考没有
  回答」时落 no_answer 文案）——本模块不做拒绝，只截断。
"""

import json
from typing import Any

from django.core.serializers.json import DjangoJSONEncoder

#: 单条消息内容落库上限（与动作结果/长文档回答同量级；超出截断并标记）
MAX_CONTENT_STORED = 20000
#: 思考内容落库上限（与聊天室 message/ai.py 同口径）
MAX_REASONING_STORED = 4000


def normalize_feature(value: Any) -> str:
    """入口标识归一（非法值回落 docs，防御式：端点已按 feature 路由）。"""
    from ai.models.ai import AiChatMessage

    text = str(value or "").strip().lower()
    valid = {choice[0] for choice in AiChatMessage.Feature.choices}
    return text if text in valid else str(AiChatMessage.Feature.DOCS)


def coerce_int_pk(value: Any) -> int | None:
    """整数主键归一（非法值返回 None）。

    查询层直接吃非法字符串会抛 ``ValueError``（Field 'id' expected a number），
    DRF 不归一该异常，端点会裸奔成 500——非法 id 语义上就是「找不到」。
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def coerce_uuid_pk(value: Any) -> Any:
    """UUID 主键归一（非法值返回 None）：理由同上（``UUIDField`` 转换失败抛 ValidationError）。"""
    import uuid

    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        return None


def clip_content(text: str) -> str:
    text = text or ""
    if len(text) <= MAX_CONTENT_STORED:
        return text
    return text[:MAX_CONTENT_STORED] + "…"


def clip_reasoning(text: str) -> str:
    text = text or ""
    if len(text) <= MAX_REASONING_STORED:
        return text
    return text[:MAX_REASONING_STORED] + "…"


def _json_safe(value: Any) -> Any:
    """JSON 安全化：未知类型统一转字符串（NL 结果行可能含 UUID/Decimal/datetime）。"""
    try:
        return json.loads(json.dumps(value, cls=DjangoJSONEncoder, default=str))
    except (TypeError, ValueError):
        return {}


def _normalize_sources(sources: Any) -> list[dict[str, Any]]:
    """出处归一：历史演示数据把标题存成裸字符串，读取侧补成契约对象。

    ``path`` 为空表示该出处不可溯源（前端只展示标题、不提供点击回查）。
    """
    if not isinstance(sources, list):
        return []
    return [item if isinstance(item, dict) else {"title": str(item), "path": "", "chunk_index": 0} for item in sources]


def message_payload(row: Any) -> dict[str, Any]:
    """消息行 → 前端契约（历史与流式 done 共用）。"""
    if row is None:
        return {}
    extra = row.extra or {}
    if extra.get("sources"):
        extra = {**extra, "sources": _normalize_sources(extra["sources"])}
    return {
        "id": row.pk,
        "feature": row.feature,
        "role": row.role,
        "content": row.content,
        "reasoning": row.reasoning,
        "feedback": row.feedback or "",
        "conversation_id": str(row.conversation_id) if row.conversation_id else "",
        "extra": extra,
        "created_time": row.created_time.isoformat() if row.created_time else "",
    }


def conversation_payload(conversation: Any, message_count: int | None = None) -> dict[str, Any]:
    """会话行 → 前端契约。"""
    if conversation is None:
        return {}
    payload: dict[str, Any] = {
        "id": str(conversation.pk),
        "feature": conversation.feature,
        "title": conversation.title or "",
        "updated_time": conversation.updated_time.isoformat() if conversation.updated_time else "",
    }
    if message_count is not None:
        payload["message_count"] = message_count
    return payload
