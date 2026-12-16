#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手对话持久化门面：助手页三入口（文档问答 / 数据查询 / 指令执行）消息流。

- 落库收口在 ``chat_persist.persist_message``：各视图只调它，序列化契约唯一
  （``chat_payload.message_payload``），前端历史渲染与流式 done 载荷共用同一份
  结构，避免「本地拼装」与「服务端存储」漂移；
- 读取按 ``(creator, feature)`` 过滤：用户只能看到自己的消息流（history 端点不
  接受用户参数）；
- 与聊天室同口径：内容与思考都按上限截断落库（``MAX_CONTENT_STORED`` /
  ``MAX_REASONING_STORED``）；空内容的兜底文案由调用方负责（如「只有思考没有
  回答」时落 no_answer 文案）——截断侧不做拒绝。

实现按「载荷 / 落库 / 会话」三段落在同级模块（``chat_payload`` /
``chat_persist`` / ``chat_conversation``），本模块只做组合与再导出，保证
``from ai.services.assistant.ai_chat import ...`` 的导入路径、名字与签名不变。
"""

from ai.services.assistant.chat_conversation import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    clear_history,
    create_or_rename_conversation,
    delete_conversation,
    delete_message,
    ensure_conversation,
    list_conversations,
    load_history,
    resolve_conversation,
    set_feedback,
    system_error_message,
    truncate_messages,
)

# 不在 ``__all__`` 里的成员同样按旧路径再导出：既有调用面（含测试对
# ``coerce_int_pk`` / ``backfill_legacy_conversations`` 的导入）保持不变；
# 冗余别名是 PEP 484 的显式再导出写法，isort 会逐条排列。
from ai.services.assistant.chat_payload import (
    MAX_CONTENT_STORED as MAX_CONTENT_STORED,
)
from ai.services.assistant.chat_payload import (
    MAX_REASONING_STORED as MAX_REASONING_STORED,
)
from ai.services.assistant.chat_payload import (
    _json_safe as _json_safe,
)
from ai.services.assistant.chat_payload import (
    _normalize_sources as _normalize_sources,
)
from ai.services.assistant.chat_payload import (
    clip_content,
    clip_reasoning,
    conversation_payload,
    message_payload,
    normalize_feature,
)
from ai.services.assistant.chat_payload import (
    coerce_int_pk as coerce_int_pk,
)
from ai.services.assistant.chat_payload import (
    coerce_uuid_pk as coerce_uuid_pk,
)
from ai.services.assistant.chat_persist import (
    _touch_conversation as _touch_conversation,
)
from ai.services.assistant.chat_persist import (
    backfill_legacy_conversations as backfill_legacy_conversations,
)
from ai.services.assistant.chat_persist import (
    persist_message,
)
from common.utils import get_logger

logger = get_logger(__name__)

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
