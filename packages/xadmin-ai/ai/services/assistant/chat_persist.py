#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手对话落库层：消息写入、会话活跃刷新与存量消息归组。

落库收口在本模块：各视图只调 ``persist_message``；截断 / JSON 安全化 / 入口归一
复用 ``chat_payload``（本模块只向下依赖它，不反向被其依赖）。
"""

from typing import Any

from ai.services.assistant.chat_payload import _json_safe, clip_content, clip_reasoning, normalize_feature
from common.utils import get_logger

logger = get_logger(__name__)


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
