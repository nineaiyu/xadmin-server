# -*- coding: utf-8 -*-
"""MCP 服务端令牌 scope：PAT 路径范围同时约束 MCP 端点（纵深防御）。

MCP 端点是普通 DRF 视图，认证链首个成功认证器即施加 scope 判定
（``common.core.permission.check_pat_scope``）：凭证范围不含 ``/api/ai/mcp``
时请求在进入 JSON-RPC 之前即被拒；范围覆盖时与 Web 控制台同权限面。
本用例把该契约钉在真实认证链上，避免「换认证方式后 MCP 变成无 scope 通道」。
"""

import pytest
from rest_framework.test import APIClient

from identity.services.token_issue import issue_access_token

pytestmark = pytest.mark.django_db

MCP_URL = "/api/ai/mcp"


@pytest.fixture
def ai_settings(settings):
    settings.AI_ASSISTANT_ENABLED = True
    settings.AI_BASE_URL = "https://ai.example.com/v1"
    settings.AI_API_KEY = "sk-test"
    settings.AI_MODEL = "test-model"
    settings.AI_ACTION_ENABLED = True
    return settings


def _pat_client(scopes, user):
    _token, raw = issue_access_token(creator=user, name="mcp-scope-probe", scopes=scopes)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Pat {raw}")
    return client


def _initialize(client):
    return client.post(
        MCP_URL,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        format="json",
    )


class TestPatScope:
    def test_scope_outside_mcp_path_rejected(self, superuser, ai_settings):
        """仅放行用户接口的凭证不能调 MCP（403，且不进 JSON-RPC 处理）。"""
        response = _initialize(_pat_client(["/api/identity/user"], superuser))
        assert response.status_code == 403
        assert "jsonrpc" not in response.json()

    def test_scope_covering_mcp_path_allowed(self, superuser, ai_settings):
        client = _pat_client(["/api/ai/mcp"], superuser)
        response = _initialize(client)
        assert response.status_code == 200
        assert response.json()["result"]["serverInfo"]["name"] == "xadmin"
        # 同一凭证 tools/list 正常下发（scope 只收窄入口，不动权限面）
        tools = client.post(
            MCP_URL, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, format="json"
        ).json()
        assert tools["result"]["tools"]

    def test_empty_scope_stays_unrestricted(self, superuser, ai_settings):
        """存量凭证兼容：空 scope = 不限范围（语义不变）。"""
        response = _initialize(_pat_client([], superuser))
        assert response.status_code == 200
