# -*- coding: utf-8 -*-
"""非对象请求体回归：JSON 数组 / 标量体按空体处理给可读拒绝，不得 500。

``request.data`` 在非对象请求体时是 list / str，裸 ``.get`` 会抛 AttributeError
裸奔成 500。各入口统一经 ``ai.views.payload.request_payload`` 归一，这里逐端点
回归（流式入口的响应形态断言见 ``test_ai_assistant.TestNonObjectBody``）。

各端点的「空体」语义不同，因此断言按既有契约写：大多数给可读 1001，
``conversations`` 空体即新建会话（1000），``batch-toggle`` 走 DRF 参数错误（400）。
"""

import pytest

from ai.models.ai import AiProfile
from ai.models.mcp import McpServer

pytestmark = pytest.mark.django_db

ASSISTANT_URL = "/api/ai/assistant"
KNOWLEDGE_URL = "/api/ai/knowledge-documents"
MCP_URL = "/api/ai/mcp-servers"
PROFILES_URL = "/api/ai/profiles"


@pytest.fixture
def configured_profile():
    """已配置档案（base_url + api_key + model 齐全，探测端点才会走到取参）。"""
    profile = AiProfile.objects.create(name="数组体档案", base_url="https://ai.example.com/v1", model="test-model")
    profile.api_key_plain = "sk-test"
    profile.save()
    return profile


@pytest.fixture
def probe_task(monkeypatch):
    """探测任务桩：只排队不执行（避免真实外呼供应商）。"""

    class _Task:
        id = "probe-task-stub"
        state = "PENDING"

        @staticmethod
        def delay(*args, **kwargs):
            return _Task()

    monkeypatch.setattr("ai.tasks.probe_ai_profile_task", _Task())
    return _Task


@pytest.fixture
def mcp_server():
    return McpServer.objects.create(name="数组体桩", url="https://mcp.example.com/mcp", allowed_tools=["echo"])


class TestAssistantChatEndpoints:
    def test_conversations_array_body_treated_as_empty(self, auth_client):
        """数组体等价空体：conversations 空体语义就是「新建会话」，返回 1000。"""
        response = auth_client.post(f"{ASSISTANT_URL}/conversations", [], format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1000

    def test_feedback_array_body_readable(self, auth_client):
        response = auth_client.post(f"{ASSISTANT_URL}/feedback", [], format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001

    def test_feedback_scalar_body_readable(self, auth_client):
        response = auth_client.post(f"{ASSISTANT_URL}/feedback", "plain-text", format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001


class TestKnowledgeEndpoints:
    def test_batch_toggle_array_body_rejected_as_param_error(self, auth_client):
        """既有契约：缺 pks 走 DRF 参数错误（400），不得退化成 500。"""
        response = auth_client.post(f"{KNOWLEDGE_URL}/batch-toggle", [], format="json")
        assert response.status_code == 400, response.content
        assert response.json()

    def test_test_retrieve_array_body_readable(self, auth_client):
        response = auth_client.post(f"{KNOWLEDGE_URL}/test-retrieve", [], format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001

    def test_test_retrieve_scalar_body_readable(self, auth_client):
        response = auth_client.post(f"{KNOWLEDGE_URL}/test-retrieve", "plain-text", format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001

    def test_build_embeddings_array_body_readable(self, auth_client):
        response = auth_client.post(f"{KNOWLEDGE_URL}/build-embeddings", [], format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001


class TestMcpServerEndpoints:
    def test_call_array_body_asks_for_tool_name(self, auth_client, mcp_server):
        response = auth_client.post(f"{MCP_URL}/{mcp_server.pk}/call", [], format="json")
        assert response.status_code == 200, response.content
        assert response.json()["code"] == 1001


class TestProfileEndpoints:
    def test_probe_array_body_runs_with_defaults(self, auth_client, configured_profile, probe_task):
        """数组体等价空体：probe 空体语义是「按默认能力探测」，返回排队信息。"""
        response = auth_client.post(f"{PROFILES_URL}/{configured_profile.pk}/probe", [], format="json")
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["code"] == 1000, body
        assert body["data"]["task_id"] == probe_task.id
