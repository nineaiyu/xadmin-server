# -*- coding: utf-8 -*-
"""运行期注册的自定义通知渠道（非枚举 code）闭环测试。

覆盖：``register_channel`` 一次完成 spec 登记 + 渲染方法接线（可选同时登记投递 provider）；
渠道解析与消费面（``channel_spec_by_code`` / ``all_channel_specs`` / ``resolve_backend`` /
``all_backend_codes`` / ``filter_enable_backends`` / ``html_message_backends``）；
渲染映射命中自定义 code；报表渠道清单（``user_selectable`` 口径）；
运行期 provider 投递（notice / context 载荷、单渠道异常隔离、send_test_msg）；
投递无 provider 时告警跳过；``reset_channel_specs`` 清理干净；provider 注册 fail-fast。
"""

from typing import Any

import pytest

from common.core.plugin.extension_points import get_extension_registry
from common.core.plugin.host_contributions import HOST_ORIGIN_RUNTIME, host_contribution_id
from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT
from notifications.backends import BACKEND, PluginBackend, all_backend_codes, resolve_backend
from notifications.backends.specs import (
    CHANNEL_SPECS,
    ChannelSpec,
    all_channel_specs,
    channel_provider,
    channel_spec_by_code,
    register_channel_provider,
    register_channel_spec,
    reset_channel_specs,
)
from notifications.message_registry import BACKEND_MSG_RENDERERS, html_message_backends
from notifications.models import MessageContent
from notifications.notifications import Message
from notifications.registry import register_channel

CUSTOM_CODE = "acme_sms"


@pytest.fixture(autouse=True)
def _clean_channel_specs():
    reset_channel_specs()
    yield
    reset_channel_specs()


class AcmeSmsMessage(Message):
    @staticmethod
    def get_common_msg() -> dict[str, Any]:
        return {"subject": "acme", "message": "<b>acme body</b>"}


class RuntimeTestMessage(Message):
    @classmethod
    def gen_test_msg(cls):
        return cls()

    @staticmethod
    def get_common_msg() -> dict[str, Any]:
        return {"subject": "runtime-test", "message": "body"}


class TestRuntimeCustomChannelRegistration:
    def test_register_channel_wires_spec_and_renderer(self):
        spec = ChannelSpec(
            code=CUSTOM_CODE,
            module="acme",
            renderer="get_text_msg",
            html=False,
            user_selectable=True,
            label="Acme SMS",
        )
        assert register_channel(spec) is spec
        assert channel_spec_by_code(CUSTOM_CODE) == spec
        assert spec in all_channel_specs()
        assert all_channel_specs() == (*CHANNEL_SPECS, spec)
        assert BACKEND_MSG_RENDERERS[CUSTOM_CODE] == "get_text_msg"

    def test_register_channel_spec_only_still_resolves(self):
        spec = ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg")
        assert register_channel_spec(spec) is spec
        backend = resolve_backend(CUSTOM_CODE)
        assert isinstance(backend, PluginBackend)
        assert backend.code == CUSTOM_CODE

    def test_resolve_backend_and_consumers(self, settings):
        settings.ACME_SMS_ENABLED = True
        spec = ChannelSpec(
            code=CUSTOM_CODE,
            module="acme",
            renderer="get_text_msg",
            html=True,
            enable_setting="ACME_SMS_ENABLED",
            label="Acme SMS",
        )
        register_channel(spec)
        backend = resolve_backend(CUSTOM_CODE)
        assert isinstance(backend, PluginBackend)
        assert backend == CUSTOM_CODE
        assert backend.code == CUSTOM_CODE
        assert backend.plugin is False
        assert backend.label == "Acme SMS"
        assert backend.is_enable is True
        assert backend.client() is not None
        assert backend.get_account(object()) is None

        codes = all_backend_codes()
        assert codes[: len(BACKEND)] == list(BACKEND)
        assert codes[-1] == CUSTOM_CODE
        assert isinstance(codes[-1], PluginBackend)

        assert CUSTOM_CODE in html_message_backends()

        settings.ACME_SMS_ENABLED = False
        assert backend.is_enable is False
        assert BACKEND.filter_enable_backends([CUSTOM_CODE, "site_msg"]) == ["site_msg"]
        settings.ACME_SMS_ENABLED = True
        assert BACKEND.filter_enable_backends([CUSTOM_CODE, "site_msg"]) == [CUSTOM_CODE, "site_msg"]

    def test_render_mapping_hits_custom_code(self):
        register_channel(ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"))
        mapper = AcmeSmsMessage().get_backend_msg_mapper([CUSTOM_CODE])
        backend = resolve_backend(CUSTOM_CODE)
        assert mapper[backend]["message_type"] == "AcmeSmsMessage"
        assert "acme body" in mapper[backend]["message"]
        assert "<b>" not in mapper[backend]["message"]

    def test_html_channel_is_sanitized(self):
        register_channel(ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_common_msg", html=True))
        mapper = AcmeSmsMessage().get_backend_msg_mapper([CUSTOM_CODE])
        backend = resolve_backend(CUSTOM_CODE)
        assert "<b>acme body</b>" in mapper[backend]["message"]

    def test_report_notify_channel_codes_includes_runtime_custom_channel(self):
        from dataset.serializers.report import REPORT_NOTIFY_CHANNELS, report_notify_channel_codes

        assert report_notify_channel_codes() == list(REPORT_NOTIFY_CHANNELS)
        register_channel(ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg", user_selectable=True))
        register_channel(ChannelSpec(code="acme_site", module="acme", renderer="get_text_msg", user_selectable=False))
        codes = report_notify_channel_codes()
        assert codes == [*REPORT_NOTIFY_CHANNELS, CUSTOM_CODE]
        assert "acme_site" not in codes

    def test_reset_channel_specs_cleans_up(self):
        register_channel(ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"))
        assert channel_spec_by_code(CUSTOM_CODE) is not None
        reset_channel_specs()
        assert channel_spec_by_code(CUSTOM_CODE) is None
        assert all_channel_specs() == CHANNEL_SPECS
        assert resolve_backend(CUSTOM_CODE) is None
        assert CUSTOM_CODE not in all_backend_codes()
        assert CUSTOM_CODE not in BACKEND_MSG_RENDERERS
        assert CUSTOM_CODE not in html_message_backends()

    def test_register_channel_with_provider_registers_provider(self):
        def provider(notice, context=None):
            return None

        spec = ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg")
        assert register_channel(spec, provider=provider) is spec
        cid = host_contribution_id("notifications.channel", HOST_ORIGIN_RUNTIME, CUSTOM_CODE)
        contribution = get_extension_registry().get(NOTIFICATION_CHANNEL_POINT, cid)
        assert contribution is not None
        assert contribution.metadata["origin"] == HOST_ORIGIN_RUNTIME
        assert contribution.metadata["has_provider"] is True
        assert contribution.provider is provider
        assert channel_provider(CUSTOM_CODE) is provider
        assert channel_provider("not_registered") is None

    def test_reset_channel_specs_clears_provider(self):
        register_channel(
            ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"),
            provider=lambda notice, context=None: None,
        )
        assert channel_provider(CUSTOM_CODE) is not None
        reset_channel_specs()
        assert channel_provider(CUSTOM_CODE) is None
        cid = host_contribution_id("notifications.channel", HOST_ORIGIN_RUNTIME, CUSTOM_CODE)
        assert get_extension_registry().get(NOTIFICATION_CHANNEL_POINT, cid) is None

    def test_register_channel_provider_fail_fast_paths(self):
        def provider(notice, context=None):
            return None

        with pytest.raises(ValueError, match="invalid"):
            register_channel_provider("", provider)
        with pytest.raises(ValueError, match="invalid"):
            register_channel_provider("Bad-Code", provider)
        with pytest.raises(ValueError, match="builtin"):
            register_channel_provider("email", provider)
        with pytest.raises(ValueError, match="not registered"):
            register_channel_provider(CUSTOM_CODE, provider)

        register_channel(ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"))
        with pytest.raises(ValueError, match="callable"):
            register_channel_provider(CUSTOM_CODE, "not-callable")  # type: ignore[arg-type]
        assert register_channel_provider(CUSTOM_CODE, provider) is provider
        with pytest.raises(ValueError, match="already declared"):
            register_channel_provider(CUSTOM_CODE, provider)

        # register_channel 传入不可调用 provider：先校验，不留下半登记的 spec
        with pytest.raises(ValueError, match="callable"):
            register_channel(
                ChannelSpec(code="acme_other", module="acme", renderer="get_text_msg"),
                provider="not-callable",  # type: ignore[arg-type]
            )
        assert channel_spec_by_code("acme_other") is None
        assert channel_provider("acme_other") is None


class TestRuntimeCustomChannelDelivery:
    @pytest.mark.django_db
    def test_delivery_without_provider_is_skipped_with_warning(self, normal_user, caplog):
        register_channel(ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"))
        mapper = AcmeSmsMessage().get_backend_msg_mapper([CUSTOM_CODE])
        Message.send_msg([normal_user.pk], mapper)
        messages = [record.getMessage() for record in caplog.records]
        assert any("has no delivery provider registered" in message for message in messages)

    @pytest.mark.django_db
    def test_runtime_provider_receives_notice_and_context(self, normal_user):
        calls = []

        def provider(notice, context=None):
            calls.append((notice, context))
            return {"ok": True}

        register_channel(
            ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"),
            provider=provider,
        )
        backend = resolve_backend(CUSTOM_CODE)
        assert backend is not None
        client = backend.client()
        result = client.send_msg([normal_user], message="hi", subject="s", message_type="AcmeMessage")
        assert result == {"ok": True}
        assert len(calls) == 1
        notice, context = calls[0]
        assert [user.pk for user in notice["users"]] == [normal_user.pk]
        assert notice["code"] == CUSTOM_CODE
        assert notice["message_type"] == "AcmeMessage"
        assert notice["msg"] == {"subject": "s", "message": "hi"}
        assert "message_type" not in notice["msg"]
        assert context == {
            "code": CUSTOM_CODE,
            "message_type": "AcmeMessage",
            "contribution_id": "runtime",
        }

    @pytest.mark.django_db
    def test_provider_without_context_signature_still_called(self, normal_user):
        notices = []

        def provider(notice):
            notices.append(notice)

        register_channel(
            ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"),
            provider=provider,
        )
        backend = resolve_backend(CUSTOM_CODE)
        assert backend is not None
        backend.client().send_msg([normal_user], message="hi", subject="s")
        assert len(notices) == 1
        assert notices[0]["msg"] == {"subject": "s", "message": "hi"}

    @pytest.mark.django_db
    def test_delivery_through_send_msg_uses_runtime_provider(self, normal_user):
        calls = []

        def provider(notice, context=None):
            calls.append((notice, context))

        register_channel(
            ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"),
            provider=provider,
        )
        mapper = AcmeSmsMessage().get_backend_msg_mapper([CUSTOM_CODE])
        Message.send_msg([normal_user.pk], mapper)
        assert len(calls) == 1
        notice, context = calls[0]
        assert notice["code"] == CUSTOM_CODE
        assert notice["message_type"] == "AcmeSmsMessage"
        assert notice["msg"]["subject"] == "acme"
        assert context["contribution_id"] == "runtime"

    @pytest.mark.django_db
    def test_send_test_msg_includes_runtime_channel(self, normal_user):
        calls = []

        def provider(notice, context=None):
            calls.append(notice)

        register_channel(
            ChannelSpec(code=CUSTOM_CODE, module="acme", renderer="get_text_msg"),
            provider=provider,
        )
        RuntimeTestMessage.send_test_msg(user=normal_user)
        assert len(calls) == 1
        assert calls[0]["code"] == CUSTOM_CODE
        assert calls[0]["message_type"] == "RuntimeTestMessage"
        assert calls[0]["msg"]["subject"] == "runtime-test"

    @pytest.mark.django_db
    def test_provider_exception_is_isolated_per_channel(self, normal_user, caplog):
        delivered = []

        def broken(notice, context=None):
            raise RuntimeError("provider boom")

        def ok(notice, context=None):
            delivered.append(notice["code"])

        register_channel(
            ChannelSpec(code="acme_bad", module="acme", renderer="get_text_msg"),
            provider=broken,
        )
        register_channel(
            ChannelSpec(code="acme_ok", module="acme", renderer="get_text_msg"),
            provider=ok,
        )
        before = MessageContent.objects.count()
        mapper = AcmeSmsMessage().get_backend_msg_mapper(["acme_bad", "acme_ok"])
        Message.send_msg([normal_user.pk], mapper)

        assert delivered == ["acme_ok"]
        # 站内信渠道不受自定义渠道 provider 异常影响
        assert MessageContent.objects.count() == before + 1
        assert any("notification send failed" in record.getMessage() for record in caplog.records)
