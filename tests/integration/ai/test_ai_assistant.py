# -*- coding: utf-8 -*-
"""AI 使用/二开助手集成测试。

覆盖：知识库同步（分块/hash 幂等/清理）、检索评分（相关块优先）、ask 全链路
（stub LLM → 引用出处）、降级（未启用/未配置/无命中）、越权与密钥不回显、
配置测试动作。
"""

import json

import pytest
from rest_framework.test import APIClient

from ai.models.ai import AiKnowledgeChunk
from system.models import ModelLabelField

pytestmark = pytest.mark.django_db


def _iter_stream(response):
    """流式响应的字节块（测试用同步收集）。

    ASGI 实时性由 response.is_async 守护测试覆盖；此处仅需完整消费帧序列，
    异步迭代器统一经 async_to_sync 收集（同步生成器直接返回）。
    """
    content = response.streaming_content
    if getattr(response, "is_async", False):
        from asgiref.sync import async_to_sync

        async def gather():
            return [chunk async for chunk in content]

        return async_to_sync(gather)()
    return content


CONFIG_URL = "/api/ai/assistant/config"
ASSISTANT_URL = "/api/ai/assistant"
KNOWLEDGE_DOC = """# 测试知识文档

## 数据集介绍

数据集是绑定白名单模型的受控查询，执行时按调用者数据权限过滤。

## 仪表盘

仪表盘由卡片组成，卡片引用数据集并选择图表类型。
"""


@pytest.fixture
def ai_enabled(settings):
    settings.AI_ASSISTANT_ENABLED = True
    settings.AI_BASE_URL = "https://ai.example.com/v1"
    settings.AI_API_KEY = "sk-test"
    settings.AI_MODEL = "test-model"
    return settings


@pytest.fixture
def knowledge(db):
    root, _ = ModelLabelField.objects.get_or_create(
        name="identity.userinfo", defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "用户"}
    )
    for name in ("username",):
        ModelLabelField.objects.get_or_create(
            name=name, parent=root, defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": name}
        )
    # 直接落两个知识块（不依赖仓库 docs 变化）
    AiKnowledgeChunk.objects.create(
        source_path="docs/test-knowledge.md",
        title="测试知识文档",
        chunk_index=0,
        content="数据集是绑定白名单模型的受控查询，执行时按调用者数据权限过滤。",
        content_hash="a" * 64,
    )
    AiKnowledgeChunk.objects.create(
        source_path="docs/test-knowledge.md",
        title="测试知识文档",
        chunk_index=1,
        content="仪表盘由卡片组成，卡片引用数据集并选择图表类型。",
        content_hash="b" * 64,
    )


class _FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class StubLLM:
    """记录请求的假 LLM：固定回答。"""

    def __init__(self, answer="根据 [1] 的说明，数据集执行时会按数据权限过滤。"):
        self.answer = answer
        self.requests = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.requests.append({"url": url, "json": json, "headers": headers})
        return _FakeResponse({"choices": [{"message": {"content": self.answer}}]})


@pytest.fixture
def stub_llm(monkeypatch):
    stub = StubLLM()
    monkeypatch.setattr(
        "integrations.sdk.ai.chat.ChatCompletionsClient._request", lambda self, url, kwargs: stub.post(url, **kwargs)
    )
    return stub


class TestKnowledgeSync:
    def test_sync_creates_chunks(self, tmp_path, monkeypatch, settings):
        from ai.models.ai import AiKnowledgeDocument
        from ai.services.assistant import ai as ai_utils
        from ai.services.knowledge import ai_knowledge

        doc = tmp_path / "docs"
        doc.mkdir()
        (doc / "demo.md").write_text("# Demo\n\n## Alpha\n\n内容甲\n\n## Beta\n\n内容乙", encoding="utf-8")
        # 实现位于 ai_knowledge（ai.services.assistant.ai 仅再导出），patch 目标须与实现同源
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", doc)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])

        summary = ai_utils.sync_knowledge()
        # created 为文档级计数（同步登记文档实体 + 重建分块）
        assert summary["created"] == 1
        document = AiKnowledgeDocument.objects.get(path="docs/demo.md")
        assert document.chunk_count == 3
        chunks = AiKnowledgeChunk.objects.filter(source_path__endswith="demo.md").order_by("chunk_index")
        assert chunks[1].title == "Demo"
        assert "内容甲" in chunks[1].content

        # 幂等：重复同步不新增
        again = ai_utils.sync_knowledge()
        assert again["created"] == 0 and again["total"] == 3

    def test_sync_skips_cleanup_when_no_document_found(self, tmp_path, monkeypatch):
        """扫描不到任何文档时跳过清理：无法区分「全被删」与「镜像未带 docs/」。"""
        from ai.services.assistant import ai as ai_utils
        from ai.services.knowledge import ai_knowledge

        AiKnowledgeChunk.objects.create(source_path="docs/gone.md", chunk_index=0, content="旧", content_hash="x" * 64)
        doc = tmp_path / "docs"
        doc.mkdir()
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", doc)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])
        summary = ai_utils.sync_knowledge()
        assert summary["removed"] == 0
        assert summary["cleanup_skipped"] is True
        assert AiKnowledgeChunk.objects.filter(source_path="docs/gone.md").exists()

    def test_sync_removes_stale_when_scan_has_documents(self, tmp_path, monkeypatch):
        from ai.services.assistant import ai as ai_utils
        from ai.services.knowledge import ai_knowledge

        AiKnowledgeChunk.objects.create(source_path="docs/gone.md", chunk_index=0, content="旧", content_hash="x" * 64)
        doc = tmp_path / "docs"
        doc.mkdir()
        (doc / "alive.md").write_text("# Alive\n\n仍然存在的文档", encoding="utf-8")
        monkeypatch.setattr(ai_knowledge, "DOCS_DIR", doc)
        monkeypatch.setattr(ai_knowledge, "ROOT_DOCS", [])
        summary = ai_utils.sync_knowledge()
        assert summary["removed"] >= 1
        assert not AiKnowledgeChunk.objects.filter(source_path="docs/gone.md").exists()


class TestRetrieve:
    def test_relevant_chunk_first(self, knowledge):
        from ai.services.assistant.ai import retrieve

        results = retrieve("数据集怎么过滤数据？")
        assert results
        assert "数据集" in results[0]["chunk"].content

    def test_no_match_empty(self, knowledge):
        from ai.services.assistant.ai import retrieve

        assert retrieve("完全无关的量子力学问题") == []


class TestAsk:
    def test_full_chain_with_citations(self, ai_enabled, knowledge, stub_llm, auth_client):
        response = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何做数据权限过滤？"}, format="json")
        assert response.status_code == 200, response.data
        body = response.json()["data"]
        assert "数据权限" in body["answer"]
        assert body["sources"] and body["sources"][0]["path"] == "docs/test-knowledge.md"
        # LLM 请求体：system 约束 + 检索上下文 + 问题
        messages = stub_llm.requests[0]["json"]["messages"]
        assert messages[0]["role"] == "system"
        assert "[1]" in messages[1]["content"]
        assert "数据权限过滤" in messages[1]["content"]

    def test_disabled_rejected(self, knowledge, auth_client, settings):
        settings.AI_ASSISTANT_ENABLED = False
        response = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "什么是数据集"}, format="json")
        assert response.json()["code"] == 1001

    def test_llm_failure_readable(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """LLM 失败 → 归一为可读文案（不透传内部英文错误；思考型模型单独提示）。"""
        from django.utils.translation import gettext

        from integrations.sdk.ai.chat import AiSdkError

        monkeypatch.setattr(
            "integrations.sdk.ai.chat.ChatCompletionsClient.chat",
            lambda self, messages, temperature=0.2: (_ for _ in ()).throw(AiSdkError("provider down")),
        )
        response = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何过滤"}, format="json")
        assert response.json()["code"] == 1001
        assert response.json()["detail"] == str(gettext("AI service is temporarily unavailable"))

    def test_llm_empty_answer_readable(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """空回答（思考过长截断）→ 可读文案给出重试/换模型建议。"""
        from django.utils.translation import gettext

        from integrations.sdk.ai.chat import AiSdkError

        monkeypatch.setattr(
            "integrations.sdk.ai.chat.ChatCompletionsClient.chat",
            lambda self, messages, temperature=0.2: (_ for _ in ()).throw(
                AiSdkError("The AI provider returned an empty answer")
            ),
        )
        response = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何过滤"}, format="json")
        assert response.json()["code"] == 1001
        assert response.json()["detail"] == str(
            gettext("The model returned an empty answer; please retry or switch models")
        )

    def test_no_match_falls_back_to_general_answer(self, ai_enabled, knowledge, auth_client, stub_llm):
        """知识库无命中：不再拒绝提问，降级为通用对话（回答可用、sources 为空）。"""
        response = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "量子力学"}, format="json")
        assert response.status_code == 200, response.data
        body = response.json()["data"]
        assert body["answer"]
        assert body["sources"] == []
        # system prompt 声明知识库无匹配、不得编造引用（中文译文生效时按中文断言）
        messages = stub_llm.requests[0]["json"]["messages"]
        system_prompt = messages[0]["content"]
        assert (
            "knowledge base has no matching documents" in system_prompt
            or "知识库中没有与该问题匹配的文档" in system_prompt
        )

    def test_follow_up_retrieval_uses_prior_question(self, ai_enabled, knowledge, auth_client, stub_llm):
        """指代不明的追问：按当前问题无命中，拼上一轮提问重试检索后命中并带出处。"""
        first = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何做数据权限过滤？"}, format="json")
        assert first.json()["data"]["sources"]
        second = auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "那它是什么？"}, format="json")
        body = second.json()["data"]
        assert body["sources"], "追问应通过上一轮提问拼接命中知识库"
        assert body["sources"][0]["path"] == "docs/test-knowledge.md"

    def test_normal_user_allowed_with_menu(self, normal_user, knowledge, ai_enabled, stub_llm):
        """权限门控：授予菜单权限点的普通用户可提问。"""
        from system.models import Menu, MenuMeta

        meta = MenuMeta.objects.create(title="ask:AiAssistant")
        menu = Menu.objects.create(
            name="ask:AiAssistant",
            path="api/ai/assistant/ask$",
            method="POST",
            menu_type=Menu.MenuChoices.PERMISSION,
            meta=meta,
        )
        normal_user.roles.first().menu.set([menu])
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        response = client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何过滤"}, format="json")
        assert response.status_code == 200

    def test_normal_user_without_menu_rejected(self, normal_user, knowledge, ai_enabled, stub_llm):
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        assert client.post(f"{ASSISTANT_URL}/ask", {"question": "x"}, format="json").status_code == 403


class TestClearHistory:
    """「新对话」：清空当前用户当前入口的消息流（上下文随历史清空而隔离）。"""

    def test_clear_only_current_feature(self, ai_enabled, knowledge, auth_client, stub_llm):
        from ai.models.ai import AiChatMessage

        user = auth_client.handler._force_user
        auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何过滤"}, format="json")
        assert AiChatMessage.objects.filter(feature="docs", creator=user).exists()
        # 其它入口的消息不应被波及
        AiChatMessage.objects.create(feature="nl", role="user", content="其它入口消息", creator=user, modifier=user)
        response = auth_client.delete(f"{ASSISTANT_URL}/history?feature=docs")
        assert response.json()["data"]["deleted"] >= 1
        assert not AiChatMessage.objects.filter(feature="docs", creator=user).exists()
        assert AiChatMessage.objects.filter(feature="nl", creator=user).exists()
        # 历史接口随之为空（清空即新对话）
        hist = auth_client.get(f"{ASSISTANT_URL}/history?feature=docs")
        assert hist.json()["data"]["results"] == []

    def test_clear_isolated_between_users(self, ai_enabled, knowledge, auth_client, normal_user, api_client):
        from ai.models.ai import AiChatMessage

        AiChatMessage.objects.create(
            feature="docs", role="user", content="管理员消息", creator=auth_client.handler._force_user
        )
        AiChatMessage.objects.create(feature="docs", role="user", content="普通用户消息", creator=normal_user)
        auth_client.delete(f"{ASSISTANT_URL}/history?feature=docs")
        assert not AiChatMessage.objects.filter(creator=auth_client.handler._force_user).exists()
        assert AiChatMessage.objects.filter(creator=normal_user, feature="docs").exists()


class TestConversations:
    """多会话管理：创建/列表/重命名/删除/隔离 + 发送归属。"""

    def test_create_list_rename_delete(self, ai_enabled, auth_client):
        created = auth_client.post(
            f"{ASSISTANT_URL}/conversations", {"feature": "docs", "title": "第一话题"}, format="json"
        )
        assert created.json()["code"] == 1000, created.json()
        conv_id = created.json()["data"]["id"]
        listed = auth_client.get(f"{ASSISTANT_URL}/conversations?feature=docs").json()["data"]["results"]
        assert any(item["id"] == conv_id and item["title"] == "第一话题" for item in listed)
        renamed = auth_client.post(
            f"{ASSISTANT_URL}/conversations", {"feature": "docs", "id": conv_id, "title": "改名"}, format="json"
        )
        assert renamed.json()["data"]["title"] == "改名"
        deleted = auth_client.delete(f"{ASSISTANT_URL}/conversations?id={conv_id}")
        assert deleted.json()["code"] == 1000
        remaining = auth_client.get(f"{ASSISTANT_URL}/conversations?feature=docs").json()["data"]["results"]
        assert all(item["id"] != conv_id for item in remaining)

    def test_send_scoped_to_conversation(self, ai_enabled, knowledge, auth_client, stub_llm):
        """消息与历史按会话隔离：A 会话的提问不出现在 B 会话历史。"""
        conv_a = auth_client.post(f"{ASSISTANT_URL}/conversations", {"feature": "docs"}, format="json").json()["data"][
            "id"
        ]
        conv_b = auth_client.post(f"{ASSISTANT_URL}/conversations", {"feature": "docs"}, format="json").json()["data"][
            "id"
        ]
        auth_client.post(
            f"{ASSISTANT_URL}/ask",
            {"question": "数据集如何过滤", "conversation_id": conv_a},
            format="json",
        )
        history_a = auth_client.get(f"{ASSISTANT_URL}/history?feature=docs&conversation_id={conv_a}").json()["data"]
        history_b = auth_client.get(f"{ASSISTANT_URL}/history?feature=docs&conversation_id={conv_b}").json()["data"]
        assert history_a["results"] and all(item["conversation_id"] == conv_a for item in history_a["results"])
        assert history_b["results"] == []

    def test_gate_rejection_creates_no_conversation(self, auth_client, settings):
        """门禁拒绝且无需落库：不创建空会话（下次成功提问才建）。"""
        from ai.models.ai import AiConversation

        settings.AI_NL_QUERY_ENABLED = False
        response = auth_client.post(f"{ASSISTANT_URL}/nl-query/interpret", {"question": "有多少用户"}, format="json")
        assert response.json()["code"] == 1001
        assert not AiConversation.objects.filter(feature="nl").exists()

    def test_foreign_conversation_rejected(self, ai_enabled, auth_client, normal_user, api_client):
        created = auth_client.post(f"{ASSISTANT_URL}/conversations", {"feature": "docs"}, format="json")
        conv_id = created.json()["data"]["id"]
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        # 非本人会话不可用于发送（越权 fail-closed：无菜单权限 403 或会话校验 1001）
        response = client.post(f"{ASSISTANT_URL}/ask", {"question": "x", "conversation_id": conv_id}, format="json")
        assert response.status_code == 403 or response.json()["code"] == 1001


class TestMessageOps:
    """消息级操作：单条删除 / 会话截断（编辑重发、替换式重生成）/ 反馈。"""

    def test_delete_single_message(self, ai_enabled, knowledge, auth_client, stub_llm):
        from ai.models.ai import AiChatMessage

        auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何过滤"}, format="json")
        row = AiChatMessage.objects.filter(role="user").first()
        response = auth_client.delete(f"{ASSISTANT_URL}/messages?id={row.pk}")
        assert response.json()["data"]["deleted"] == 1
        assert not AiChatMessage.objects.filter(pk=row.pk).exists()

    def test_truncate_from_message(self, ai_enabled, knowledge, auth_client, stub_llm):
        from ai.models.ai import AiChatMessage

        auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "第一问"}, format="json")
        conv_id = AiChatMessage.objects.filter(feature="docs").first().conversation_id
        second = auth_client.post(
            f"{ASSISTANT_URL}/ask", {"question": "第二问", "conversation_id": str(conv_id)}, format="json"
        ).json()["data"]["message"]
        user_rows = list(
            AiChatMessage.objects.filter(feature="docs", role="user").order_by("id").values_list("pk", "content")
        )
        second_user = next(pk for pk, content in user_rows if content == "第二问")
        deleted = auth_client.delete(f"{ASSISTANT_URL}/messages?conversation_id={conv_id}&from_id={second_user}")
        assert deleted.json()["data"]["deleted"] >= 2
        assert not AiChatMessage.objects.filter(pk__gte=second_user).exists()
        _ = second  # 仅用于确认第二轮回答已落库

    def test_feedback_toggle(self, ai_enabled, knowledge, auth_client, stub_llm):
        from ai.models.ai import AiChatMessage

        auth_client.post(f"{ASSISTANT_URL}/ask", {"question": "数据集如何过滤"}, format="json")
        assistant = AiChatMessage.objects.filter(role="assistant").first()
        up = auth_client.post(f"{ASSISTANT_URL}/feedback", {"message_id": assistant.pk, "value": "up"}, format="json")
        assert up.json()["data"]["feedback"] == "up"
        cancel = auth_client.post(f"{ASSISTANT_URL}/feedback", {"message_id": assistant.pk, "value": ""}, format="json")
        assert cancel.json()["data"]["feedback"] == ""
        invalid = auth_client.post(
            f"{ASSISTANT_URL}/feedback", {"message_id": assistant.pk, "value": "x"}, format="json"
        )
        assert invalid.json()["code"] == 1001


class TestInvalidIdParams:
    """非法主键不得 500：UUID/整数转换失败按「找不到」处理，返回可读 1001 / 空结果。"""

    def test_delete_conversation_invalid_id(self, auth_client):
        response = auth_client.delete(f"{ASSISTANT_URL}/conversations?id=not-a-uuid")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001

    def test_history_invalid_conversation_id(self, auth_client):
        response = auth_client.get(f"{ASSISTANT_URL}/history", {"conversation_id": "not-a-uuid"})
        assert response.status_code == 200, response.content
        assert response.json()["data"]["results"] == []

    def test_clear_history_invalid_conversation_id(self, auth_client):
        response = auth_client.delete(f"{ASSISTANT_URL}/history?conversation_id=not-a-uuid")
        assert response.status_code == 200, response.content
        assert response.json()["data"]["deleted"] == 0

    def test_delete_message_invalid_id(self, auth_client):
        response = auth_client.delete(f"{ASSISTANT_URL}/messages?id=abc")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001

    def test_truncate_messages_invalid_ids(self, auth_client):
        response = auth_client.delete(f"{ASSISTANT_URL}/messages?conversation_id=x&from_id=y")
        assert response.status_code == 200, response.content
        assert response.json()["data"]["deleted"] == 0

    def test_feedback_invalid_message_id(self, auth_client):
        response = auth_client.post(f"{ASSISTANT_URL}/feedback", {"message_id": "abc", "value": "up"}, format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001


class TestNonObjectBody:
    """非对象请求体（JSON 数组 / 标量）：按空体处理给可读拒绝，不得因 .get 抛 500。

    两类入口的归一函数不同（``_docs_question_and_conversation`` /
    ``_request_payload``），这里逐端点回归，避免新增入口漏掉归一。
    """

    WRITE_ENDPOINTS = (
        f"{ASSISTANT_URL}/ask",
        f"{ASSISTANT_URL}/ask/stream",
        f"{ASSISTANT_URL}/action/interpret/stream",
        f"{ASSISTANT_URL}/action/execute",
        f"{ASSISTANT_URL}/nl-query/interpret",
        f"{ASSISTANT_URL}/nl-query/interpret/stream",
        f"{ASSISTANT_URL}/nl-query/run",
    )

    @pytest.mark.parametrize("url", WRITE_ENDPOINTS)
    def test_array_body_rejected_readably(self, ai_enabled, knowledge, auth_client, url):
        response = auth_client.post(url, [], format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001

    @pytest.mark.parametrize("url", (f"{ASSISTANT_URL}/nl-query/interpret", f"{ASSISTANT_URL}/nl-query/run"))
    def test_scalar_body_rejected_readably(self, ai_enabled, knowledge, auth_client, url):
        response = auth_client.post(url, "plain-text", format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001


class TestSource:
    """出处点击溯源：按 path + chunk_index 回查知识块全文。"""

    def test_returns_chunk_content(self, ai_enabled, knowledge, auth_client):
        response = auth_client.get(f"{ASSISTANT_URL}/source", {"path": "docs/test-knowledge.md", "chunk_index": 0})
        body = response.json()
        assert body["code"] == 1000, body
        assert "数据权限过滤" in body["data"]["content"]
        assert body["data"]["chunk_index"] == 0

    def test_invalid_params_rejected(self, ai_enabled, knowledge, auth_client):
        assert auth_client.get(f"{ASSISTANT_URL}/source", {"path": "docs/x.md"}).json()["code"] == 1001
        assert auth_client.get(f"{ASSISTANT_URL}/source", {"chunk_index": 0}).json()["code"] == 1001

    def test_missing_chunk_readable(self, ai_enabled, knowledge, auth_client):
        response = auth_client.get(f"{ASSISTANT_URL}/source", {"path": "docs/gone.md", "chunk_index": 9})
        assert response.json()["code"] == 1001

    @staticmethod
    def _grant_source_permission(user):
        """授予 source 端点所属 GET 权限点（与 status/history 共用同一路径正则）。"""
        from system.models import Menu, MenuMeta

        meta = MenuMeta.objects.create(title="status:AiAssistant")
        menu = Menu.objects.create(
            name="status:AiAssistant",
            path="api/ai/assistant/(status|source)$",
            method="GET",
            menu_type=Menu.MenuChoices.PERMISSION,
            meta=meta,
        )
        user.roles.first().menu.set([menu])

    @staticmethod
    def _upload_document(owner, name: str, content: str):
        """落一份上传文档（路径带上传者命名空间）+ 单个知识块，返回 path。"""
        from ai.models.ai import AiKnowledgeChunk, AiKnowledgeDocument

        path = f"upload/{owner.pk}/{name}.md"
        AiKnowledgeDocument.objects.create(
            path=path,
            source_type=AiKnowledgeDocument.SourceType.UPLOAD,
            title=name,
            creator=owner,
            modifier=owner,
        )
        AiKnowledgeChunk.objects.create(
            source_path=path, title=name, chunk_index=0, content=content, content_hash="c" * 64
        )
        return path

    def test_other_user_upload_not_readable(self, ai_enabled, settings, normal_user):
        """越权读：他人私有上传不在可见域内，出处接口不得按路径直读原文。"""
        from identity.models import UserInfo

        owner = UserInfo.objects.create_user(username="ai-upload-owner", password="Test@123456")
        path = self._upload_document(owner, "private", "机密内容：他人私有上传正文")
        # 数据权限开启且本人无授权 → 他人上传仅对本人/授权可见（与检索同一口径）
        settings.PERMISSION_DATA_ENABLED = True
        self._grant_source_permission(normal_user)
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        body = client.get(f"{ASSISTANT_URL}/source", {"path": path, "chunk_index": 0}).json()
        assert body["code"] == 1001, body

    def test_own_upload_readable(self, ai_enabled, settings, normal_user):
        """本人上传仍在可见域内：可见域收口不得误伤自己的出处回查。"""
        path = self._upload_document(normal_user, "own", "本人上传正文：数据权限过滤说明")
        settings.PERMISSION_DATA_ENABLED = True
        self._grant_source_permission(normal_user)
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=normal_user)
        body = client.get(f"{ASSISTANT_URL}/source", {"path": path, "chunk_index": 0}).json()
        assert body["code"] == 1000, body
        assert body["data"]["content"] == "本人上传正文：数据权限过滤说明"


class TestConfigApi:
    def test_anonymous_rejected(self, api_client):
        assert api_client.get(CONFIG_URL).status_code == 401

    def test_retrieve_masks_key(self, auth_client):
        body = auth_client.get(CONFIG_URL).json()["data"]
        assert "AI_API_KEY" not in body
        # 默认值已灰度转正为 True；回显的是 Config 默认值（无 Setting 行时）
        assert body["AI_ASSISTANT_ENABLED"] is True

    def test_partial_update_encrypts_key(self, auth_client):
        response = auth_client.patch(
            CONFIG_URL,
            {
                "AI_ASSISTANT_ENABLED": True,
                "AI_BASE_URL": "https://ai.example.com/v1",
                "AI_API_KEY": "sk-super-secret",
                "AI_MODEL": "deepseek-chat",
            },
            format="json",
        )
        assert response.status_code == 200, response.data
        from settings.models import Setting

        row = Setting.objects.get(name="AI_API_KEY")
        assert row.encrypted is True
        assert "sk-super-secret" not in (row.value or "")

    def test_status_action(self, auth_client, knowledge, ai_enabled):
        body = auth_client.get(f"{ASSISTANT_URL}/status").json()["data"]
        assert body["enabled"] is True and body["configured"] is True
        assert body["chunks"] == 2

    def test_connection_test(self, auth_client, stub_llm):
        response = auth_client.post(
            CONFIG_URL,
            {"AI_BASE_URL": "https://ai.example.com/v1", "AI_API_KEY": "sk", "AI_MODEL": "m"},
            format="json",
        )
        assert response.status_code == 200, response.data
        # 成功结论为固定可读文案（不回显模型原文，防拒答/闲聊污染）
        assert str(response.json()["detail"]) in {"AI provider OK", "模型服务连接正常"}

    def test_connection_test_missing_url(self, auth_client):
        response = auth_client.post(CONFIG_URL, {"AI_API_KEY": "sk"}, format="json")
        assert response.json()["code"] == 1001

    def test_connection_test_accepts_form_encoded_body(self, auth_client, stub_llm):
        """表单/多值请求体（multipart）：标量不得被 dict(MultiValueDict) 变成列表。

        回归：``dict(request.data)`` 会把 QueryDict 的值变成单元素列表，随后
        ``str()`` 得到 "['https://…']"——连接测试被误判为非法地址（用户明明填了 https）。
        """
        response = auth_client.post(
            CONFIG_URL,
            {"AI_BASE_URL": "https://form.example.com/v1", "AI_API_KEY": "sk-form", "AI_MODEL": "form-model"},
            format="multipart",
        )
        assert response.status_code == 200, response.data
        assert response.json()["code"] == 1000, response.json()
        sent = stub_llm.requests[0]
        assert sent["url"] == "https://form.example.com/v1/chat/completions"
        assert sent["headers"]["Authorization"] == "Bearer sk-form"

    @staticmethod
    def _activate_profile(base_url="https://profile.example.com/v1", model="profile-model"):
        from ai.models.ai import AiProfile
        from ai.services.assistant.ai import set_active_profile

        profile = AiProfile.objects.create(name="激活档案", base_url=base_url, model=model)
        profile.api_key_plain = "sk-profile"
        profile.save()
        set_active_profile(profile, True)
        return profile

    def test_connection_test_prefers_form_over_active_profile(self, auth_client, stub_llm):
        """表单值优先于激活档案（回归）：旧实现走 ai_credentials()（档案优先），
        已有激活档案时表单填的值被整体忽略——填了错误地址点测试仍报"连通正常"。"""
        self._activate_profile()
        response = auth_client.post(
            CONFIG_URL,
            {"AI_BASE_URL": "https://form.example.com/v1", "AI_API_KEY": "sk-form", "AI_MODEL": "form-model"},
            format="json",
        )
        assert response.status_code == 200, response.data
        sent = stub_llm.requests[0]
        assert sent["url"] == "https://form.example.com/v1/chat/completions"
        assert sent["json"]["model"] == "form-model"
        assert sent["headers"]["Authorization"] == "Bearer sk-form"

    def test_connection_test_falls_back_to_active_profile(self, auth_client, stub_llm):
        """表单缺省项按激活档案兜底：只填模型时，地址/密钥用档案的（部分填写可测）。"""
        self._activate_profile()
        response = auth_client.post(CONFIG_URL, {"AI_MODEL": "form-model"}, format="json")
        assert response.status_code == 200, response.data
        sent = stub_llm.requests[0]
        assert sent["url"] == "https://profile.example.com/v1/chat/completions"
        assert sent["json"]["model"] == "form-model"
        assert sent["headers"]["Authorization"] == "Bearer sk-profile"

    def test_connection_test_private_http_url_rejected(self, auth_client):
        """内网 http 地址走不出站守卫（与档案序列化器同口径，私网默认拒绝）。"""
        response = auth_client.post(
            CONFIG_URL,
            {"AI_BASE_URL": "http://192.168.1.10:11434/v1", "AI_API_KEY": "sk", "AI_MODEL": "m"},
            format="json",
        )
        assert response.status_code == 400, response.data

    def test_connection_test_https_private_ip_rejected(self, auth_client):
        """https 私网 IP 字面量同样拒绝（写入侧 IP 字面量直接做归属校验）。"""
        response = auth_client.post(
            CONFIG_URL,
            {"AI_BASE_URL": "https://10.0.0.5/v1", "AI_API_KEY": "sk", "AI_MODEL": "m"},
            format="json",
        )
        assert response.status_code == 400, response.data

    def test_save_private_base_url_rejected(self, auth_client):
        """保存路径（PATCH）同样挂出站守卫：不能把内网地址存成 AI_BASE_URL。"""
        response = auth_client.patch(CONFIG_URL, {"AI_BASE_URL": "https://10.0.0.5/v1"}, format="json")
        assert response.status_code == 400, response.data

    def test_connection_test_loopback_http_allowed(self, auth_client, stub_llm):
        """守卫不过度拦截：loopback http（本地联调）仍放行。"""
        response = auth_client.post(
            CONFIG_URL,
            {"AI_BASE_URL": "http://127.0.0.1:11434/v1", "AI_API_KEY": "sk", "AI_MODEL": "m"},
            format="json",
        )
        assert response.status_code == 200, response.data
        assert stub_llm.requests[0]["url"].startswith("http://127.0.0.1:11434/v1")

    def test_connection_test_profile_fallback_private_url_rejected(self, auth_client):
        """表单未填地址、回落到私网档案地址时：视图层守卫拒绝（code 1001），不发起请求。"""
        self._activate_profile(base_url="http://192.168.1.5:8000/v1", model="profile-model")
        response = auth_client.post(CONFIG_URL, {"AI_MODEL": "form-model"}, format="json")
        assert response.json()["code"] == 1001


class TestAskStream:
    """文档问答流式（SSE）：meta → reasoning* → delta* → done | error。

    增量解析走真实的 ChatCompletionsClient.chat_stream 消费路径（monkeypatch
    chat_stream 产出事件；SSE 帧解析本身由 test_chat_stream.py 覆盖）。
    """

    STREAM_URL = f"{ASSISTANT_URL}/ask/stream"

    @staticmethod
    def _parse_sse(response):
        frames = []
        buffer = b""
        for chunk in _iter_stream(response):
            buffer += chunk if isinstance(chunk, bytes) else str(chunk).encode()
            while b"\n\n" in buffer:
                raw, buffer = buffer.split(b"\n\n", 1)
                event, data = "message", ""
                for line in raw.decode().splitlines():
                    if line.startswith("event:"):
                        event = line[len("event:") :].strip()
                    elif line.startswith("data:"):
                        data = line[len("data:") :].strip()
                frames.append((event, json.loads(data) if data else {}))
        return frames

    def test_disabled_gate_returns_json(self, knowledge, auth_client, settings):
        """头前门禁失败仍走 JSON 1001（前端按普通接口错误提示）。"""
        settings.AI_ASSISTANT_ENABLED = False
        response = auth_client.post(self.STREAM_URL, {"question": "什么是数据集"}, format="json")
        assert response.status_code == 200
        assert response.json()["code"] == 1001

    def test_event_order_with_reasoning_and_sources(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """事件序 meta → reasoning → delta* → done；done 携带 answer 与出处；写审计。"""

        async def fake_stream(self, messages, **kwargs):
            yield {"type": "reasoning", "text": "先检索文档"}
            yield {"type": "content", "text": "根据 [1]"}
            yield {"type": "content", "text": " 的说明。"}

        monkeypatch.setattr("integrations.sdk.ai.async_chat.AsyncChatCompletionsClient.chat_stream", fake_stream)
        response = auth_client.post(self.STREAM_URL, {"question": "数据集如何过滤"}, format="json")
        assert response["Content-Type"] == "text/event-stream"
        frames = self._parse_sse(response)
        assert [event for event, __ in frames] == ["meta", "reasoning", "delta", "delta", "done"]
        assert frames[1][1]["delta"] == "先检索文档"
        done = frames[-1][1]
        assert done["answer"] == "根据 [1] 的说明。"
        assert done["sources"] and done["sources"][0]["path"] == "docs/test-knowledge.md"

        from audit.models import OperationLog

        assert OperationLog.objects.filter(module="AI:ask").exists()

    def test_no_match_stream_general_answer(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """知识库无命中：流式同样降级为通用回答（done.sources 为空）。"""

        async def fake_stream(self, messages, **kwargs):
            yield {"type": "content", "text": "通用回答"}

        monkeypatch.setattr("integrations.sdk.ai.async_chat.AsyncChatCompletionsClient.chat_stream", fake_stream)
        frames = self._parse_sse(auth_client.post(self.STREAM_URL, {"question": "量子力学"}, format="json"))
        assert [event for event, __ in frames] == ["meta", "delta", "done"]
        done = frames[-1][1]
        assert done["answer"] == "通用回答"
        assert done["sources"] == []

    def test_only_reasoning_error_event(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """只有思考没有回答：error 事件带可读文案（思考已单独上屏，前端保留面板）。"""
        from django.utils.translation import gettext as _t

        async def fake_stream(self, messages, **kwargs):
            yield {"type": "reasoning", "text": "想了很久没结论"}

        monkeypatch.setattr("integrations.sdk.ai.async_chat.AsyncChatCompletionsClient.chat_stream", fake_stream)
        frames = self._parse_sse(auth_client.post(self.STREAM_URL, {"question": "数据集如何过滤"}, format="json"))
        assert [event for event, __ in frames] == ["meta", "reasoning", "error"]
        assert frames[-1][1]["detail"] == _t("The model did not provide a final answer; please retry or switch models")

    def test_accept_header_negotiation(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """浏览器 fetch（Accept: text/event-stream）不得 406（ViewSet 按 action 覆写渲染器）。"""

        async def fake_stream(self, messages, **kwargs):
            yield {"type": "content", "text": "答案"}

        monkeypatch.setattr("integrations.sdk.ai.async_chat.AsyncChatCompletionsClient.chat_stream", fake_stream)
        response = auth_client.post(
            self.STREAM_URL, {"question": "数据集如何过滤"}, format="json", HTTP_ACCEPT="text/event-stream"
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "text/event-stream"
        assert self._parse_sse(response)[-1][0] == "done"

    def test_stream_uses_async_iterator(self, ai_enabled, knowledge, auth_client, monkeypatch):
        """ASGI 实时性守护：streaming_content 必须是异步迭代器（同步生成器会被 Django 攒住）。"""

        async def fake_stream(self, messages, **kwargs):
            yield {"type": "content", "text": "答案"}

        monkeypatch.setattr("integrations.sdk.ai.async_chat.AsyncChatCompletionsClient.chat_stream", fake_stream)
        response = auth_client.post(self.STREAM_URL, {"question": "数据集如何过滤"}, format="json")
        assert response.is_async is True
