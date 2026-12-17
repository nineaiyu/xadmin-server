# -*- coding: utf-8 -*-
"""插件通知渠道扩展点（core.notification.channel）接线测试。

覆盖：贡献合并进渠道规格 / 动态解析（不扩 BACKEND 枚举）/ 元数据校验与冲突跳过 /
渲染与 HTML 净化 / 投递调用 provider（含异常隔离与异步 JSON 往返）/ 订阅页渠道清单 /
测试消息发送 / 卸载后即时失效。
"""

import json

import pytest

from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT
from notifications.backends import (
    BACKEND,
    PluginBackend,
    all_backend_codes,
    resolve_backend,
)
from notifications.backends.specs import CHANNEL_SPECS, all_channel_specs
from notifications.message_registry import html_message_backends
from notifications.models import MessageContent
from notifications.notifications import Message

pytestmark = pytest.mark.django_db

SYSTEM_SUB_URL = "/api/notifications/system-msg-subscription"
USER_SUB_URL = "/api/notifications/user-msg-subscription"


@pytest.fixture(autouse=True)
def _reset_extensions():
    reset_extension_points()
    yield
    reset_extension_points()


def _register(
    code="acme_push",
    *,
    cid="unit.acme_push",
    provider=None,
    metadata=None,
    priority=0,
):
    meta = {"code": code, "label": "Acme Push", "renderer": "get_text_msg", **(metadata or {})}
    if provider is None:

        def provider(notice, context=None):
            return None

    return get_extension_hub().register(
        NOTIFICATION_CHANNEL_POINT,
        cid,
        provider,
        priority=priority,
        package="unit_plugin",
        metadata=meta,
    )


class HtmlMockMessage(Message):
    """携带固定 HTML 内容的测试消息：驱动插件渠道渲染分支。"""

    def get_common_msg(self) -> dict:
        return {"subject": "acme-subject", "message": "<b>正文</b><script>alert(1)</script>"}


class PluginTestMessage(Message):
    """无订阅上下文的消息类型：供 send_test_msg 链路验证。"""

    @classmethod
    def gen_test_msg(cls):
        return cls()

    def get_common_msg(self) -> dict:
        return {"subject": "plugin-test", "message": "body"}


class TestPluginChannelSpecs:
    def test_contribution_merges_into_specs_and_resolves(self):
        _register()
        specs = all_channel_specs()
        assert len(specs) == len(CHANNEL_SPECS) + 1
        spec = next(item for item in specs if item.code == "acme_push")
        assert spec.plugin is True
        assert spec.label == "Acme Push"
        assert spec.renderer == "get_text_msg"
        assert spec.user_selectable is True
        assert spec.module == ""

        backend = resolve_backend("acme_push")
        assert isinstance(backend, PluginBackend)
        assert backend == "acme_push"
        assert backend.code == "acme_push"
        assert str(backend) == "acme_push"
        assert backend.label == "Acme Push"
        assert backend.is_enable is True
        assert resolve_backend("email") is BACKEND.EMAIL
        assert resolve_backend("no_such_channel") is None
        # str 子类可作 dict key / JSON key
        assert {backend: 1}["acme_push"] == 1
        assert json.loads(json.dumps({backend: {"a": 1}})) == {"acme_push": {"a": 1}}

    def test_unregister_restores_builtin_specs(self):
        _register()
        assert resolve_backend("acme_push") is not None
        get_extension_hub().unregister(NOTIFICATION_CHANNEL_POINT, "unit.acme_push")
        assert all_channel_specs() == CHANNEL_SPECS
        assert resolve_backend("acme_push") is None

    def test_enable_setting_and_account_field(self, settings, normal_user):
        _register(metadata={"enable_setting": "ACME_PUSH_ENABLED", "account_field": "email"})
        normal_user.email = "acme@example.com"
        normal_user.save(update_fields=["email"])
        backend = resolve_backend("acme_push")
        settings.ACME_PUSH_ENABLED = False
        assert backend.is_enable is False
        settings.ACME_PUSH_ENABLED = True
        assert backend.is_enable is True
        assert backend.get_account(normal_user) == "acme@example.com"

        _register("acme_no_account", cid="unit.acme_no_account", metadata={"label": ""})
        no_account = resolve_backend("acme_no_account")
        assert no_account.label == "acme_no_account"
        assert no_account.is_enable is True
        assert no_account.get_account(normal_user) is None

    def test_invalid_code_and_conflict_are_skipped(self, caplog):
        _register("email", cid="unit.conflict_email")
        _register("Bad-Code", cid="unit.bad_code")
        _register(metadata={"code": ""}, cid="unit.empty_code")
        assert all_channel_specs() == CHANNEL_SPECS
        assert resolve_backend("email") is BACKEND.EMAIL
        messages = [record.getMessage() for record in caplog.records]
        assert any("invalid code" in message for message in messages)
        assert any("conflicts with existing channel" in message for message in messages)

    def test_duplicate_plugin_code_keeps_highest_priority(self):
        _register(cid="unit.low", priority=0, metadata={"label": "Low"})
        _register(cid="unit.high", priority=10, metadata={"label": "High"})
        specs = [spec for spec in all_channel_specs() if spec.code == "acme_push"]
        assert len(specs) == 1
        assert specs[0].label == "High"

    def test_missing_renderer_falls_back_to_common_msg(self, caplog):
        _register(metadata={"renderer": "no_such_renderer"})
        spec = next(item for item in all_channel_specs() if item.code == "acme_push")
        assert spec.renderer == "get_common_msg"
        assert any("missing renderer" in record.getMessage() for record in caplog.records)
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_push"])
        plugin_msg = mapper[resolve_backend("acme_push")]
        # 回退 get_common_msg：保留原始 HTML 且无 HTML 净化
        assert plugin_msg["message"] == "<b>正文</b><script>alert(1)</script>"

    def test_filter_enable_backends_and_html_specs(self, settings):
        _register(metadata={"enable_setting": "ACME_PUSH_ENABLED", "html": True})
        settings.ACME_PUSH_ENABLED = False
        assert BACKEND.filter_enable_backends(["acme_push", "site_msg", "unknown"]) == ["site_msg"]
        settings.ACME_PUSH_ENABLED = True
        assert BACKEND.filter_enable_backends(["acme_push", "site_msg", "unknown"]) == ["acme_push", "site_msg"]
        assert "acme_push" in html_message_backends()
        assert BACKEND.EMAIL in html_message_backends()

    def test_all_backend_codes_appends_plugin_after_builtin(self):
        _register()
        codes = all_backend_codes()
        assert codes[: len(BACKEND)] == list(BACKEND)
        assert codes[-1] == "acme_push"
        assert isinstance(codes[-1], PluginBackend)


class TestPluginChannelRendering:
    def test_text_renderer_used(self):
        _register(metadata={"renderer": "get_text_msg", "html": False})
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_push"])
        plugin_msg = mapper[resolve_backend("acme_push")]
        assert plugin_msg["subject"] == "acme-subject"
        assert "正文" in plugin_msg["message"]
        assert "<b>" not in plugin_msg["message"]
        assert plugin_msg["message_type"] == "HtmlMockMessage"

    def test_html_channel_is_sanitized(self):
        _register(metadata={"renderer": "get_html_msg", "html": True})
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_push"])
        plugin_msg = mapper[resolve_backend("acme_push")]
        assert "<b>正文</b>" in plugin_msg["message"]
        assert "<script" not in plugin_msg["message"]

    def test_builtin_renderer_override_still_wins(self):
        """内置渠道的 register_backend_msg 覆盖语义不受插件渲染分支影响。"""

        class OverrideMessage(Message):
            def get_mock_channel_msg(self) -> dict:
                return {"subject": "mock", "message": "via registry"}

        from notifications.message_registry import BACKEND_MSG_RENDERERS, register_backend_msg

        snapshot = dict(BACKEND_MSG_RENDERERS)
        try:
            register_backend_msg(BACKEND.SITE_MSG, "get_mock_channel_msg")
            mapper = OverrideMessage().get_backend_msg_mapper([])
            assert mapper[BACKEND.SITE_MSG]["message"] == "via registry"
        finally:
            BACKEND_MSG_RENDERERS.clear()
            BACKEND_MSG_RENDERERS.update(snapshot)


class TestRegisterBackendMsgPluginCode:
    """register_backend_msg 对插件 / 自定义渠道 code 的边界。"""

    def test_plugin_code_registered_and_used(self):
        from notifications.message_registry import BACKEND_MSG_RENDERERS, register_backend_msg

        class AcmeSmsMessage(Message):
            def get_acme_sms_msg(self) -> dict:
                return {"subject": "acme", "message": "via plugin registry"}

        snapshot = dict(BACKEND_MSG_RENDERERS)
        try:
            _register("acme_sms", cid="unit.acme_sms")
            assert register_backend_msg("acme_sms", "get_acme_sms_msg") == "get_acme_sms_msg"
            assert BACKEND_MSG_RENDERERS["acme_sms"] == "get_acme_sms_msg"
            # PluginBackend(str) 与字符串 key 按值一致，get_backend_msg_mapper 可直接命中
            backend = resolve_backend("acme_sms")
            assert isinstance(backend, PluginBackend)
            assert BACKEND_MSG_RENDERERS[backend] == "get_acme_sms_msg"
            mapper = AcmeSmsMessage().get_backend_msg_mapper(["acme_sms"])
            assert mapper[backend]["message"] == "via plugin registry"
        finally:
            BACKEND_MSG_RENDERERS.clear()
            BACKEND_MSG_RENDERERS.update(snapshot)

    def test_builtin_enum_value_keeps_backend_member_key(self):
        from notifications.message_registry import BACKEND_MSG_RENDERERS, register_backend_msg

        snapshot = dict(BACKEND_MSG_RENDERERS)
        try:
            register_backend_msg("email", "get_email_msg")
            assert BACKEND_MSG_RENDERERS[BACKEND.EMAIL] == "get_email_msg"
        finally:
            BACKEND_MSG_RENDERERS.clear()
            BACKEND_MSG_RENDERERS.update(snapshot)

    @pytest.mark.parametrize("bad", ["", "Bad-Code", "1abc", "acme sms", None, 123, object()])
    def test_invalid_backend_raises_value_error(self, bad):
        from notifications.message_registry import register_backend_msg

        with pytest.raises(ValueError):
            register_backend_msg(bad, "get_text_msg")


class TestPluginChannelDelivery:
    def test_send_msg_invokes_provider_with_notice(self, normal_user):
        calls = []

        def provider(notice, context=None):
            calls.append((notice, context))

        _register(provider=provider)
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_push"])
        Message.send_msg([normal_user.pk], mapper)

        assert len(calls) == 1
        notice, context = calls[0]
        assert [user.pk for user in notice["users"]] == [normal_user.pk]
        assert notice["code"] == "acme_push"
        assert notice["message_type"] == "HtmlMockMessage"
        assert notice["msg"]["subject"] == "acme-subject"
        assert "message_type" not in notice["msg"]
        assert context == {
            "code": "acme_push",
            "message_type": "HtmlMockMessage",
            "contribution_id": "unit.acme_push",
        }

    def test_provider_without_context_signature_still_called(self, normal_user):
        notices = []
        _register(provider=lambda notice: notices.append(notice))
        Message.send_msg([normal_user.pk], {"acme_push": {"subject": "s", "message": "m"}})
        assert len(notices) == 1
        assert notices[0]["msg"] == {"subject": "s", "message": "m"}
        assert notices[0]["message_type"] == ""

    def test_async_json_roundtrip_keeps_plugin_channel(self, normal_user):
        calls = []
        _register(provider=lambda notice, context=None: calls.append(notice))
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_push"])
        safe = Message._json_safe_backends_msg_mapper(mapper)
        assert "acme_push" in safe
        assert safe["acme_push"]["message_type"] == "HtmlMockMessage"
        Message.send_msg([normal_user.pk], safe)
        assert len(calls) == 1
        assert calls[0]["message_type"] == "HtmlMockMessage"

    def test_provider_exception_is_isolated_per_channel(self, normal_user, caplog):
        delivered = []

        def broken(notice, context=None):
            raise RuntimeError("provider boom")

        _register("acme_bad", cid="unit.acme_bad", provider=broken, metadata={"label": "Bad"})
        _register(
            "acme_ok",
            cid="unit.acme_ok",
            provider=lambda notice, context=None: delivered.append(notice["code"]),
            metadata={"label": "Ok"},
        )
        before = MessageContent.objects.count()
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_bad", "acme_ok"])
        Message.send_msg([normal_user.pk], mapper)

        assert delivered == ["acme_ok"]
        # 站内信渠道不受插件异常影响
        assert MessageContent.objects.count() == before + 1
        assert any("notification send failed" in record.getMessage() for record in caplog.records)

    def test_unregistered_plugin_channel_is_skipped(self, normal_user, caplog):
        _register()
        mapper = HtmlMockMessage().get_backend_msg_mapper(["acme_push"])
        get_extension_hub().unregister(NOTIFICATION_CHANNEL_POINT, "unit.acme_push")
        Message.send_msg([normal_user.pk], mapper)
        messages = [record.getMessage() for record in caplog.records]
        assert any("Unknown notification backend" in message for message in messages)

    def test_send_test_msg_includes_plugin_channel(self, normal_user):
        calls = []
        _register(provider=lambda notice, context=None: calls.append(notice))
        PluginTestMessage.send_test_msg(user=normal_user)
        assert len(calls) == 1
        assert calls[0]["code"] == "acme_push"
        assert calls[0]["message_type"] == "PluginTestMessage"
        assert calls[0]["msg"]["subject"] == "plugin-test"


class TestPluginChannelSubscriptionViews:
    def test_system_backends_view_lists_plugin_channel(self, auth_client):
        _register()
        data = auth_client.get(f"{SYSTEM_SUB_URL}/backends").data["data"]
        labels = {item["value"]: item["label"] for item in data}
        assert labels["acme_push"] == "Acme Push"
        assert "site_msg" in labels

    def test_personal_backends_view_respects_user_selectable(self, auth_client):
        _register("acme_site", cid="unit.acme_site", metadata={"label": "Site Only", "user_selectable": False})
        _register()
        system = {item["value"] for item in auth_client.get(f"{SYSTEM_SUB_URL}/backends").data["data"]}
        personal = {item["value"] for item in auth_client.get(f"{USER_SUB_URL}/backends").data["data"]}
        assert {"acme_site", "acme_push"} <= system
        assert "acme_push" in personal
        assert "acme_site" not in personal
