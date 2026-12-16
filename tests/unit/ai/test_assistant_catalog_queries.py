# -*- coding: utf-8 -*-
"""AI 助手状态 / 工具目录的重复 SQL 收敛。

- ``status``：可用性与配置各调一次 ``is_configured`` 会让同一条激活档案查询重复发
  三次；改为一次解析后内存分流，响应里的 ``enabled`` / ``configured`` 仍与
  ``is_enabled()`` / ``is_configured()`` 的结论一致。
- ``tools``：动态表单动作的「可用性判定」与「目录附加信息」各取一次表单清单，
  同一条查询重复发；改为请求内复用后每条请求只查一次。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

pytestmark = pytest.mark.django_db

STATUS_URL = "/api/ai/assistant/status"
TOOLS_URL = "/api/ai/assistant/tools"
PROFILE_SQL = 'FROM "ai_aiprofile"'
FORM_SQL = 'FROM "dataset_dynamicform"'


@pytest.fixture
def ai_actions_on(settings):
    """开启 AI 动作灰度开关：状态端点才会展开动作目录、工具目录才会构建。"""
    settings.AI_ACTION_ENABLED = True


def _sql(ctx, needle):
    return [q["sql"] for q in ctx.captured_queries if needle in q["sql"]]


class TestAssistantStatusQueries:
    @pytest.fixture
    def active_profile(self):
        from ai.models.ai import AiProfile

        return AiProfile.objects.create(
            name="状态端点档案",
            base_url="https://ai.example.com/v1",
            api_key="sk-test",
            model="test-model",
            purpose=AiProfile.Purpose.CHAT,
            is_active=True,
        )

    def test_active_profile_resolved_once(self, auth_client, ai_actions_on, active_profile):
        from ai.services.assistant.ai_config import is_configured, is_enabled

        assert auth_client.get(STATUS_URL).status_code == 200
        with CaptureQueriesContext(connection) as ctx:
            response = auth_client.get(STATUS_URL)

        assert response.status_code == 200, response.data
        # 有激活 chat 档案时一次命中：状态端点只解析一次激活档案
        assert len(_sql(ctx, PROFILE_SQL)) == 1, _sql(ctx, PROFILE_SQL)

        data = response.data["data"]
        for key in ("enabled", "configured", "chunks", "synced_at", "action_enabled", "actions"):
            assert key in data, key
        # 数值口径不变：仍等于改前分别调用两个判定的结论（动作开关已开启）
        assert data["configured"] is is_configured()
        assert data["enabled"] is is_enabled()
        assert data["action_enabled"] is is_enabled()


class TestAssistantToolsQueries:
    @pytest.fixture
    def dynamic_form(self, superuser):
        from dataset.models import DynamicForm

        return DynamicForm.objects.create(name="工具目录表单", schema={"fields": []}, creator=superuser)

    def test_form_catalog_read_once(self, auth_client, ai_actions_on, dynamic_form):
        assert auth_client.get(TOOLS_URL).status_code == 200
        with CaptureQueriesContext(connection) as ctx:
            response = auth_client.get(TOOLS_URL)

        assert response.status_code == 200, response.data
        assert len(_sql(ctx, FORM_SQL)) == 1, _sql(ctx, FORM_SQL)

        data = response.data["data"]
        assert data["action_enabled"] is True
        names = {entry["name"] for entry in data["tools"]}
        assert "dform.submit" in names
        dform = next(entry for entry in data["tools"] if entry["name"] == "dform.submit")
        assert [form["form_id"] for form in dform["forms"]] == [str(dynamic_form.pk)]
