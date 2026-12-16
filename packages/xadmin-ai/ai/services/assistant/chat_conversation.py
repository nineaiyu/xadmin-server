#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手会话与历史层：历史读取 / 清空、会话解析与增删改、消息级操作。

读取按 ``(creator, feature)`` 过滤：用户只能看到自己的消息流（history 端点不
接受用户参数）。落库走 ``chat_persist``，序列化契约走 ``chat_payload``——
本模块只做查询编排与入参归一，不重定义载荷形状。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from ai.services.assistant.chat_payload import (
    coerce_int_pk,
    coerce_uuid_pk,
    conversation_payload,
    message_payload,
    normalize_feature,
)
from ai.services.assistant.chat_persist import persist_message

#: 历史分页默认/上限
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def load_history(
    user: Any,
    feature: str,
    before_id: Any = None,
    limit: Any = None,
    conversation_id: Any = None,
) -> dict[str, Any]:
    """按会话（或 ``(creator, feature)`` 全量）拉历史：时间正序，``has_more`` 表示还有更早的。"""
    from ai.models.ai import AiChatMessage

    try:
        size = int(limit or DEFAULT_PAGE_SIZE)
    except (TypeError, ValueError):
        size = DEFAULT_PAGE_SIZE
    size = max(1, min(size, MAX_PAGE_SIZE))

    queryset = AiChatMessage.objects.filter(creator=user, feature=normalize_feature(feature))
    if conversation_id:
        conversation_pk = coerce_uuid_pk(conversation_id)
        if conversation_pk is None:
            # 非法会话 id：视作无该会话（不可匹配任何行），不把转换异常抛成 500
            return {"results": [], "has_more": False}
        queryset = queryset.filter(conversation_id=conversation_pk)
    if before_id:
        try:
            queryset = queryset.filter(id__lt=int(before_id))
        except (TypeError, ValueError):
            pass
    rows = list(queryset.order_by("-id")[: size + 1])
    has_more = len(rows) > size
    rows = rows[:size]
    rows.reverse()
    return {"results": [message_payload(row) for row in rows], "has_more": has_more}


def clear_history(user: Any, feature: Any, conversation_id: Any = None) -> int:
    """清空当前用户指定入口（或指定会话）的全部消息，返回删除条数。"""
    from ai.models.ai import AiChatMessage

    queryset = AiChatMessage.objects.filter(creator=user, feature=normalize_feature(feature))
    if conversation_id:
        conversation_pk = coerce_uuid_pk(conversation_id)
        if conversation_pk is None:
            return 0
        queryset = queryset.filter(conversation_id=conversation_pk)
    deleted, __ = queryset.delete()
    return int(deleted or 0)


# ------------------------------------------------------------------ 会话管理


def resolve_conversation(user: Any, feature: Any, conversation_id: Any = None, *, create: bool = True) -> Any:
    """解析发送/读取目标会话：指定 id（校验本人入口归属）→ 最近会话 → 新建。

    返回 AiConversation（``create=False`` 且无任何会话时返回 None，供门禁
    先行的入口按需落库——被拒绝且无需持久化的请求不会产生空会话）；
    非法/越权 id 抛可读 ValidationError。
    """
    from django.core.exceptions import ValidationError as DjangoValidationError

    from ai.models.ai import AiConversation

    feature = normalize_feature(feature)
    if conversation_id:
        conversation_pk = coerce_uuid_pk(conversation_id)
        conversation = (
            AiConversation.objects.filter(pk=conversation_pk, creator=user, feature=feature).first()
            if conversation_pk is not None
            else None
        )
        if conversation is None:
            raise DjangoValidationError(_("Conversation not found"))
        return conversation
    conversation = AiConversation.objects.filter(creator=user, feature=feature).order_by("-updated_time").first()
    if conversation is not None or not create:
        return conversation
    return AiConversation.objects.create(
        creator=user,
        modifier=user,
        feature=feature,
        dept_belong=getattr(user, "dept", None),
    )


def ensure_conversation(user: Any, feature: Any, conversation: Any = None) -> Any:
    """取落库目标会话：已有则原样返回，未指定则复用最近会话或新建。

    与 ``resolve_conversation(create=False)`` 配合：门禁阶段只解析不建会话，
    真正落库前再调用本函数，避免被拒绝的请求留下空会话。
    """
    if conversation is not None:
        return conversation
    return resolve_conversation(user, feature, None)


def list_conversations(user: Any, feature: Any) -> list[dict[str, Any]]:
    """当前用户指定入口的会话列表（按活跃倒序，含消息数）。"""
    from django.db.models import Count

    from ai.models.ai import AiConversation

    rows = (
        AiConversation.objects.filter(creator=user, feature=normalize_feature(feature))
        .annotate(message_total=Count("messages"))
        .order_by("-updated_time")[:50]
    )
    return [conversation_payload(row, row.message_total) for row in rows]


def create_or_rename_conversation(
    user: Any, feature: Any, conversation_id: Any = None, title: Any = None
) -> dict[str, Any]:
    """新建会话（无 id）或重命名会话（有 id）；重命名为空串恢复默认展示。"""
    from django.core.exceptions import ValidationError as DjangoValidationError

    from ai.models.ai import AiConversation

    if conversation_id:
        conversation_pk = coerce_uuid_pk(conversation_id)
        conversation = (
            AiConversation.objects.filter(pk=conversation_pk, creator=user, feature=normalize_feature(feature)).first()
            if conversation_pk is not None
            else None
        )
        if conversation is None:
            raise DjangoValidationError(_("Conversation not found"))
        conversation.title = str(title or "").strip()[:120]
        conversation.save(update_fields=["title", "updated_time"])
        return conversation_payload(conversation)
    conversation = AiConversation.objects.create(
        creator=user,
        modifier=user,
        feature=normalize_feature(feature),
        title=str(title or "").strip()[:120],
        dept_belong=getattr(user, "dept", None),
    )
    return conversation_payload(conversation, 0)


def delete_conversation(user: Any, conversation_id: Any) -> bool:
    """删除会话及其消息（级联）；只作用于本人会话。"""
    from ai.models.ai import AiConversation

    conversation_pk = coerce_uuid_pk(conversation_id)
    if conversation_pk is None:
        return False
    deleted, __ = AiConversation.objects.filter(pk=conversation_pk, creator=user).delete()
    return bool(deleted)


# ------------------------------------------------------------------ 消息级操作


def delete_message(user: Any, message_id: Any) -> bool:
    """删除单条消息（仅本人），返回是否删除。"""
    from ai.models.ai import AiChatMessage

    message_pk = coerce_int_pk(message_id)
    if message_pk is None:
        return False
    deleted, __ = AiChatMessage.objects.filter(pk=message_pk, creator=user).delete()
    return bool(deleted)


def truncate_messages(user: Any, conversation_id: Any, from_id: Any) -> int:
    """截断会话：删除 ``id >= from_id`` 的全部消息（编辑重发/替换式重生成）。"""
    from ai.models.ai import AiChatMessage

    conversation_pk = coerce_uuid_pk(conversation_id)
    message_pk = coerce_int_pk(from_id)
    if conversation_pk is None or message_pk is None:
        return 0
    queryset = AiChatMessage.objects.filter(creator=user, conversation_id=conversation_pk, id__gte=message_pk)
    deleted, __ = queryset.delete()
    return int(deleted or 0)


def set_feedback(user: Any, message_id: Any, value: Any) -> dict[str, Any]:
    """设置消息反馈（up/down/空 = 取消），仅本人 assistant 消息。"""
    from django.core.exceptions import ValidationError as DjangoValidationError

    from ai.models.ai import AiChatMessage

    feedback = str(value or "").strip().lower()
    if feedback not in ("", "up", "down"):
        raise DjangoValidationError(_("Invalid feedback value"))
    message_pk = coerce_int_pk(message_id)
    row = AiChatMessage.objects.filter(pk=message_pk, creator=user).first() if message_pk is not None else None
    if row is None or row.role != "assistant":
        raise DjangoValidationError(_("Feedback target not found"))
    row.feedback = feedback
    row.save(update_fields=["feedback"])
    return message_payload(row)


def system_error_message(user: Any, feature: str, detail: str, conversation: Any = None) -> dict[str, Any]:
    """流内失败的降级消息（落库 + 返回载荷）：前端按系统提示渲染。"""
    row = persist_message(user, feature, "system", content=detail, extra={"error": True}, conversation=conversation)
    return message_payload(row)
