# -*- coding: utf-8 -*-
"""模板预览：区分「未提供」与「显式空串」。

回归点：预览用 ``data.get(field) or 覆盖行`` 取值，显式传空串会被当成「未提供」
回退到已保存的覆盖行——编辑器里清空模板想看默认效果，拿到的永远是覆盖内容。
"""

import pytest

# 预览按 message_type 在注册表中定位实现类，需显式触发装饰器注册
import approval.notifications  # noqa: F401
from notifications.models import MessageTemplate

pytestmark = pytest.mark.django_db

PREVIEW_URL = "/api/notifications/message-templates/preview"
MESSAGE_TYPE = "ApprovalFlowMessage"
OVERRIDE_SUBJECT = "[审批] {{ subject }}"
OVERRIDE_BODY = "<p>覆盖正文 {{ title }}</p>"


@pytest.fixture
def saved_override(db):
    row = MessageTemplate.objects.create(
        message_type=MESSAGE_TYPE, subject_template=OVERRIDE_SUBJECT, body_template=OVERRIDE_BODY
    )
    return row


def _preview(client, payload):
    resp = client.post(PREVIEW_URL, {"message_type": MESSAGE_TYPE, **payload}, format="json")
    assert resp.data["code"] == 1000, resp.data
    return resp.data["data"]


class TestTemplatePreviewDraft:
    def test_omitted_fields_fall_back_to_saved_override(self, auth_client, saved_override):
        data = _preview(auth_client, {})
        assert data["subject"].startswith("[审批]")
        assert "覆盖正文" in data["message"]

    def test_explicit_empty_string_previews_default(self, auth_client, saved_override):
        """「清空看默认效果」：显式空串 = 空草稿 → 渲染代码默认模板。"""
        data = _preview(auth_client, {"subject_template": "", "body_template": ""})
        assert not data["subject"].startswith("[审批]")
        assert "覆盖正文" not in data["message"]
        assert data["subject"]

    def test_explicit_empty_body_only_keeps_subject_override(self, auth_client, saved_override):
        data = _preview(auth_client, {"body_template": ""})
        assert data["subject"].startswith("[审批]")
        assert "覆盖正文" not in data["message"]

    def test_explicit_draft_wins_over_saved_override(self, auth_client, saved_override):
        data = _preview(auth_client, {"subject_template": "[草稿] {{ subject }}", "body_template": "<p>草稿</p>"})
        assert data["subject"].startswith("[草稿]")
        assert "覆盖正文" not in data["message"]

    def test_no_saved_override_renders_default(self, auth_client):
        data = _preview(auth_client, {})
        assert data["subject"] and not data["subject"].startswith("[审批]")
