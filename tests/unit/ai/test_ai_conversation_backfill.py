# -*- coding: utf-8 -*-
"""升级收尾的 AI 存量消息归组（结构对齐路径的数据迁移补偿）。

多会话上线前的消息没有 ``conversation``：常规 ``migrate`` 由迁移里的数据操作归组，
而存量库结构对齐（``legacy_align``）只对齐结构与账本、不执行迁移数据操作，升级收尾
必须兜底；归组按 ``(creator, feature)`` 建「历史对话」，且重复执行不产生新会话。
"""

import pytest

from ai.models.ai import AiChatMessage, AiConversation
from ai.services.assistant.ai_chat import backfill_legacy_conversations
from identity.models import UserInfo

pytestmark = pytest.mark.django_db


def _orphan(user, feature: str = "docs", role: str = "user") -> AiChatMessage:
    return AiChatMessage.objects.create(creator=user, feature=feature, role=role, content="q")


def test_groups_orphans_by_creator_and_feature(superuser):
    other = UserInfo.objects.create_user(username="ai-backfill-other", password="Test@123456")
    first = _orphan(superuser)
    second = _orphan(superuser, role="assistant")
    third = _orphan(superuser, feature="nl")
    fourth = _orphan(other)

    assert backfill_legacy_conversations() == 4

    docs_conversation = AiConversation.objects.get(creator=superuser, feature="docs")
    nl_conversation = AiConversation.objects.get(creator=superuser, feature="nl")
    other_conversation = AiConversation.objects.get(creator=other, feature="docs")
    assert docs_conversation.title == "历史对话"
    assert docs_conversation.modifier_id == superuser.pk
    first.refresh_from_db()
    second.refresh_from_db()
    third.refresh_from_db()
    fourth.refresh_from_db()
    assert first.conversation_id == second.conversation_id == docs_conversation.pk
    assert third.conversation_id == nl_conversation.pk
    assert fourth.conversation_id == other_conversation.pk


def test_is_idempotent(superuser):
    _orphan(superuser)

    assert backfill_legacy_conversations() == 1
    assert backfill_legacy_conversations() == 0
    assert AiConversation.objects.filter(creator=superuser).count() == 1


def test_keeps_existing_conversation_and_skips_creatorless_messages(superuser):
    existing = AiConversation.objects.create(creator=superuser, feature="docs", title="已存在")
    kept = AiChatMessage.objects.create(
        creator=superuser, feature="docs", role="user", content="q", conversation=existing
    )
    orphan = _orphan(superuser, feature="action")
    anonymous = AiChatMessage.objects.create(feature="docs", role="user", content="q")

    assert backfill_legacy_conversations() == 1

    kept.refresh_from_db()
    orphan.refresh_from_db()
    anonymous.refresh_from_db()
    assert kept.conversation_id == existing.pk
    assert orphan.conversation_id != existing.pk
    assert anonymous.conversation_id is None
    assert AiConversation.objects.filter(creator=superuser).count() == 2
