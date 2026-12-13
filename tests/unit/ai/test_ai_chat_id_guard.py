# -*- coding: utf-8 -*-
"""AI 助手会话/消息入参健壮性：非法主键必须归一为「找不到」，不得抛成 500。

会话主键是 UUID、消息主键是自增整数：直接把它们交给查询层，非法值会抛
``django.core.exceptions.ValidationError`` / ``ValueError``，DRF 不归一这两类
异常，端点会裸奔成 500（前端只看到「服务器错误」）。
"""

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError

from ai.models.ai import AiChatMessage, AiConversation
from ai.services.assistant.ai_chat import (
    clear_history,
    coerce_int_pk,
    coerce_uuid_pk,
    create_or_rename_conversation,
    delete_conversation,
    delete_message,
    load_history,
    resolve_conversation,
    set_feedback,
    truncate_messages,
)

pytestmark = pytest.mark.django_db


class TestCoerce:
    def test_invalid_values_become_none(self):
        assert coerce_int_pk("abc") is None
        assert coerce_int_pk(None) is None
        assert coerce_uuid_pk("not-a-uuid") is None
        assert coerce_uuid_pk(None) is None

    def test_valid_values_kept(self):
        assert coerce_int_pk("12") == 12
        assert str(coerce_uuid_pk("0" * 32)) == "00000000-0000-0000-0000-000000000000"


class TestInvalidIds:
    def test_delete_conversation(self, superuser):
        assert delete_conversation(superuser, "not-a-uuid") is False

    def test_delete_message(self, superuser):
        assert delete_message(superuser, "abc") is False

    def test_truncate_messages(self, superuser):
        assert truncate_messages(superuser, "not-a-uuid", "abc") == 0

    def test_set_feedback(self, superuser):
        with pytest.raises(DjangoValidationError):
            set_feedback(superuser, "abc", "up")

    def test_load_history(self, superuser):
        assert load_history(superuser, "docs", conversation_id="not-a-uuid") == {"results": [], "has_more": False}

    def test_clear_history(self, superuser):
        assert clear_history(superuser, "docs", conversation_id="not-a-uuid") == 0

    def test_resolve_conversation(self, superuser):
        with pytest.raises(DjangoValidationError):
            resolve_conversation(superuser, "docs", "not-a-uuid")

    def test_rename_conversation(self, superuser):
        with pytest.raises(DjangoValidationError):
            create_or_rename_conversation(superuser, "docs", conversation_id="not-a-uuid", title="x")


class TestValidIdsStillWork:
    def test_message_and_conversation_delete(self, superuser):
        conversation = AiConversation.objects.create(creator=superuser, modifier=superuser, feature="docs")
        row = AiChatMessage.objects.create(
            creator=superuser, feature="docs", role="assistant", content="回答", conversation=conversation
        )

        assert delete_message(superuser, str(row.pk)) is True
        assert delete_conversation(superuser, str(conversation.pk)) is True
