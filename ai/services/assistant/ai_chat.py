#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手对话持久化：助手页三入口（文档问答 / 数据查询 / 指令执行）消息流。

- 落库收口在本模块：各视图只调 ``persist_message``，序列化契约唯一（``message_payload``），
  前端历史渲染与流式 done 载荷共用同一份结构，避免"本地拼装"与"服务端存储"漂移；
- 读取按 ``(creator, feature)`` 过滤：用户只能看到自己的消息流（history 端点不
  接受用户参数）；
- 与聊天室同口径：内容与思考都按上限截断落库（``MAX_CONTENT_STORED`` /
  ``MAX_REASONING_STORED``）；空内容的兜底文案由调用方负责（如「只有思考没有
  回答」时落 no_answer 文案）——本函数不做拒绝，只截断。
"""

import json
from typing import Any

from django.core.serializers.json import DjangoJSONEncoder
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger

logger = get_logger(__name__)

#: 单条消息内容落库上限（与动作结果/长文档回答同量级；超出截断并标记）
MAX_CONTENT_STORED = 20000
#: 思考内容落库上限（与聊天室 message/ai.py 同口径）
MAX_REASONING_STORED = 4000
#: 历史分页默认/上限
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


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


def persist_message(
    user: Any,
    feature: str,
    role: str,
    content: str = "",
    reasoning: str = "",
    extra: dict[str, Any] | None = None,
    conversation: Any = None,
) -> Any:
    """落一条助手消息；返回消息行（失败返回 None，不阻断主链路）。

    持久化失败不影响对话本身（与审计同口径：吞异常 + 日志），但调用方在
    ``done`` 载荷里应容忍 ``message`` 缺失（前端回落本地构造）。
    ``extra`` 落库前统一脱敏（与操作日志 ``desensitize_payload`` 同口径）：
    动作执行结果 / NL 查数结果等结构化载荷可能携带业务接口响应体
    （用户 / 角色字段值），历史接口会原样回吐，落库侧必须与审计侧同标高。
    ``conversation`` 非空时挂载会话：首条用户消息自动生成标题，并刷新
    会话活跃时间（会话列表按活跃排序）。
    """
    from ai.models.ai import AiChatMessage
    from common.core.oplog_recorder import desensitize_payload

    try:
        row = AiChatMessage.objects.create(
            conversation=conversation,
            feature=normalize_feature(feature),
            role=role,
            content=clip_content(content),
            reasoning=clip_reasoning(reasoning),
            extra=_json_safe(desensitize_payload(extra or {})),
            creator=user,
            modifier=user,
            dept_belong=getattr(user, "dept", None),
        )
        _touch_conversation(conversation, role=role, content=content)
        return row
    except Exception:  # noqa: BLE001 对话持久化失败不影响问答/执行本身
        logger.warning("persist AI chat message failed. feature:%s role:%s", feature, role, exc_info=True)
        return None


def _touch_conversation(conversation: Any, role: str, content: str) -> None:
    """会话活跃时间刷新 + 首条用户消息生成标题（失败仅告警，不阻断落库）。"""
    if conversation is None:
        return
    try:
        updates: list[str] = ["updated_time"]
        if role == "user" and not (conversation.title or "").strip():
            title = " ".join((content or "").split())[:30]
            if title:
                conversation.title = title
                updates.append("title")
        conversation.save(update_fields=updates)
    except Exception:  # noqa: BLE001 会话元数据属附加能力
        logger.warning("touch AI conversation failed. pk:%s", getattr(conversation, "pk", None), exc_info=True)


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


def backfill_legacy_conversations() -> int:
    """把无会话归属的存量消息按 ``(creator, feature)`` 归入自动创建的「历史对话」。

    多会话上线前的消息没有 ``conversation``：常规 ``migrate`` 由迁移里的数据操作归组，
    而存量库结构对齐（``legacy_align``）只对齐结构与账本、不执行迁移数据操作，因此
    升级收尾（``post_upgrade``）需要这一步补偿。幂等：无孤儿消息时不建会话。
    返回本次归组的消息条数。
    """
    from django.db.models import Count

    from ai.models.ai import AiChatMessage, AiConversation

    groups = (
        AiChatMessage.objects.filter(conversation__isnull=True, creator__isnull=False)
        .values("creator_id", "feature")
        .annotate(total=Count("id"))
    )
    grouped = 0
    for group in groups:
        conversation = AiConversation.objects.create(
            creator_id=group["creator_id"],
            modifier_id=group["creator_id"],
            feature=group["feature"],
            title="历史对话",
        )
        grouped += AiChatMessage.objects.filter(
            creator_id=group["creator_id"],
            feature=group["feature"],
            conversation__isnull=True,
        ).update(conversation=conversation)
    return grouped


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


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "clear_history",
    "clip_content",
    "clip_reasoning",
    "conversation_payload",
    "create_or_rename_conversation",
    "delete_conversation",
    "delete_message",
    "ensure_conversation",
    "list_conversations",
    "load_history",
    "message_payload",
    "normalize_feature",
    "persist_message",
    "resolve_conversation",
    "set_feedback",
    "system_error_message",
    "truncate_messages",
]
