# -*- coding: utf-8 -*-
"""integrations 官方包被 PACKAGE_DISABLE 摘除后的优雅降级守护。

摘除后外部服务适配器（短信 / IM / AI 供应商客户端）的契约缝解析为空实现；
业务消费点必须在运行期按「组件不可用」优雅降级，不能把 PackageDisabledError
暴露成 500。用例同时锁定默认装配（PACKAGE_DISABLE=[]）行为零回归。
"""

import importlib
from typing import Any

import pytest
from django.test import override_settings
from django.utils.translation import gettext as _

from settings.services import sms_service_ready

pytestmark = pytest.mark.django_db

INTEGRATIONS_OFF = {"PACKAGE_DISABLE": ["integrations"]}

SMS_READY_SETTINGS = {
    "SMS_ENABLED": True,
    "SMS_BACKEND": "alibaba",
    "ALIBABA_ACCESS_KEY_ID": "ak",
    "ALIBABA_ACCESS_KEY_SECRET": "sk",
    "ALIBABA_VERIFY_SIGN_NAME": "xadmin",
    "ALIBABA_VERIFY_TEMPLATE_CODE": "SMS_10001",
}


@pytest.fixture
def no_oauth(monkeypatch: pytest.MonkeyPatch) -> None:
    """屏蔽 OAuth provider 配置读取，排除数据库配置对能力清单的干扰。"""
    monkeypatch.setattr("identity.utils.oauth._config_providers", lambda: [])


def _reset_contract_cache() -> None:
    """清空契约解析缓存，避免摘除态解析结果残留到后续默认装配用例。"""
    import common.contracts as contracts

    for name in list(contracts._CONTRACT_OVERRIDES):
        contracts.unregister_contract(name)
    for name in contracts._CONTRACT_PROVIDERS:
        contracts.__dict__.pop(name, None)


@pytest.fixture(autouse=True)
def _isolated_contracts():
    """先以默认装配加载 URLConf/视图，再在用例间隔离契约缝缓存。

    首个请求若发生在 PACKAGE_DISABLE 摘除态，模块级 ``from common.contracts import ...``
    会把空实现写入视图/渠道模块全局符号；预加载保证默认装配绑定真实实现，
    摘除态仅通过运行期包可用性判定走降级分支。
    """
    from django.urls import get_resolver

    for module_name in (
        "ai.services.actions.interpret",
        "ai.services.assistant.ai",
        "ai.services.assistant.ai_probe",
        "ai.services.nl_query.orchestrator",
        "ai.views.assistant_settings",
        "notifications.backends",
        "settings.serializers.sms",
        "settings.views.notify_im",
        "settings.views.sms",
    ):
        importlib.import_module(module_name)
    get_resolver()
    _reset_contract_cache()
    yield
    _reset_contract_cache()


def _enable_sms(settings: Any) -> None:
    for key, value in SMS_READY_SETTINGS.items():
        setattr(settings, key, value)


def _enable_channels(settings: Any) -> None:
    """全部外部服务通知渠道开关 + 凭据齐全（默认装配下应可用）。"""
    _enable_sms(settings)
    settings.EMAIL_ENABLED = True
    settings.SMS_NOTIFY_SIGN_NAME = "xadmin"
    settings.SMS_NOTIFY_TEMPLATE_CODE = "SMS_10002"
    settings.SMS_NOTIFY_TEMPLATE_PARAM_KEY = "content"
    settings.DINGTALK_ENABLED = True
    settings.DINGTALK_APP_KEY = "key"
    settings.DINGTALK_APP_SECRET = "secret"
    settings.DINGTALK_AGENT_ID = "agent"
    settings.WECOM_ENABLED = True
    settings.WECOM_CORP_ID = "corp"
    settings.WECOM_CORP_SECRET = "secret"
    settings.WECOM_AGENT_ID = "agent"
    settings.FEISHU_ENABLED = True
    settings.FEISHU_APP_ID = "cli"
    settings.FEISHU_APP_SECRET = "secret"


class TestSmsReadinessWhenIntegrationsAbsent:
    def test_sms_not_ready_with_readable_reason(self, settings, no_oauth):
        _enable_sms(settings)
        settings.SECURITY_LOGIN_BY_SMS_ENABLED = True
        settings.SECURITY_REGISTER_BY_SMS_ENABLED = True
        settings.SECURITY_RESET_PASSWORD_BY_SMS_ENABLED = True
        settings.SECURITY_BIND_PHONE_ACCESS_ENABLED = True
        settings.EMAIL_ENABLED = False

        with override_settings(**INTEGRATIONS_OFF):
            assert sms_service_ready() is False
            sms_item = _sms_effective_item()
            assert sms_item["enabled"] is False
            assert str(_("SMS service component is not installed")) in sms_item["reasons"]
            bind_item = _bind_phone_effective_item()
            assert bind_item["enabled"] is False
            assert str(_("SMS service component is not installed")) in bind_item["reasons"]

            from identity.services.auth_capabilities import build_login_capabilities

            cap = build_login_capabilities()
            assert cap["code"]["sms"] is False
            assert cap["register"]["sms"] is False
            assert cap["reset"]["sms"] is False

    def test_capabilities_endpoint_hides_sms_channel(self, api_client, settings, no_oauth):
        _enable_sms(settings)
        settings.SECURITY_LOGIN_BY_SMS_ENABLED = True
        settings.SECURITY_REGISTER_BY_SMS_ENABLED = True
        settings.SECURITY_RESET_PASSWORD_BY_SMS_ENABLED = True
        settings.EMAIL_ENABLED = False

        with override_settings(**INTEGRATIONS_OFF):
            resp = api_client.get("/api/identity/auth/capabilities")

        data = resp.data["data"]
        assert data["code"]["sms"] is False
        assert data["register"]["sms"] is False
        assert data["reset"]["sms"] is False

    def test_default_sms_still_ready(self, settings):
        _enable_sms(settings)
        with override_settings(PACKAGE_DISABLE=[]):
            assert sms_service_ready() is True
            assert _sms_effective_item()["enabled"] is True


class TestNotificationChannelsWhenIntegrationsAbsent:
    def test_integration_backed_channels_disable(self, settings, normal_user):
        from notifications.backends import BACKEND
        from notifications.backends.dingtalk import DingTalk
        from notifications.backends.feishu import FeiShu
        from notifications.backends.sms import SMS
        from notifications.backends.wecom import WeCom

        _enable_channels(settings)
        with override_settings(**INTEGRATIONS_OFF):
            assert DingTalk.is_enable() is False
            assert WeCom.is_enable() is False
            assert FeiShu.is_enable() is False
            assert SMS.is_enable() is False
            assert BACKEND.DINGTALK.is_enable is False
            assert BACKEND.SMS.is_enable is False
            enabled = BACKEND.filter_enable_backends(
                [BACKEND.EMAIL, BACKEND.SITE_MSG, BACKEND.SMS, BACKEND.DINGTALK, BACKEND.WECOM, BACKEND.FEISHU]
            )
            enabled_values = {str(item) for item in enabled}
            assert "email" in enabled_values
            assert not enabled_values & {"sms", "dingtalk", "wecom", "feishu"}
            # 发送路径提前按未启用跳过，不实例化被摘除的 SDK 客户端
            SMS().send_msg([normal_user], "hello")
            DingTalk().send_msg([normal_user], "hello")

    def test_default_channels_still_enable(self, settings):
        from notifications.backends.dingtalk import DingTalk
        from notifications.backends.feishu import FeiShu
        from notifications.backends.sms import SMS
        from notifications.backends.wecom import WeCom

        _enable_channels(settings)
        with override_settings(PACKAGE_DISABLE=[]):
            assert DingTalk.is_enable() is True
            assert WeCom.is_enable() is True
            assert FeiShu.is_enable() is True
            assert SMS.is_enable() is True


class TestSettingsEndpointsWhenIntegrationsAbsent:
    def test_im_connectivity_test_returns_business_error(self, auth_client, settings):
        payload = {"FEISHU_ENABLED": True, "FEISHU_APP_ID": "cli", "FEISHU_APP_SECRET": "sec"}
        with override_settings(**INTEGRATIONS_OFF):
            resp = auth_client.post("/api/settings/notify/im?channel=feishu", payload, format="json")

        assert resp.status_code == 200
        assert resp.data["code"] == 1001
        assert resp.data["detail"] == str(_("IM notification service component is not installed"))

    def test_im_settings_retrieve_and_update_return_business_error(self, auth_client):
        with override_settings(**INTEGRATIONS_OFF):
            retrieved = auth_client.get("/api/settings/notify/im?channel=feishu")
            updated = auth_client.patch(
                "/api/settings/notify/im?channel=feishu", {"FEISHU_ENABLED": True}, format="json"
            )

        assert retrieved.data["code"] == 1001
        assert retrieved.data["detail"] == str(_("IM notification service component is not installed"))
        assert updated.data["code"] == 1001

    def test_sms_backends_and_config_endpoints_return_business_error(self, auth_client):
        sms_payload = {
            "ALIBABA_ACCESS_KEY_ID": "ak",
            "ALIBABA_ACCESS_KEY_SECRET": "sk",
            "ALIBABA_VERIFY_SIGN_NAME": "xadmin",
            "ALIBABA_VERIFY_TEMPLATE_CODE": "SMS_10001",
            "SMS_TEST_PHONE": "13800138000",
        }
        with override_settings(**INTEGRATIONS_OFF):
            backends = auth_client.get("/api/settings/sms/backends")
            config_get = auth_client.get("/api/settings/sms/config?category=alibaba")
            config_post = auth_client.post("/api/settings/sms/config?category=alibaba", sms_payload, format="json")
            config_patch = auth_client.patch("/api/settings/sms/config?category=alibaba", sms_payload, format="json")
            sms_patch = auth_client.patch("/api/settings/sms", {"SMS_ENABLED": True}, format="json")

        for resp in (backends, config_get, config_post, config_patch, sms_patch):
            assert resp.data["code"] == 1001, resp.data
            assert resp.data["detail"] == str(_("SMS service component is not installed"))

    def test_sms_general_effective_reports_component_missing(self, auth_client, settings):
        _enable_sms(settings)
        with override_settings(**INTEGRATIONS_OFF):
            resp = auth_client.get("/api/settings/sms")

        assert resp.status_code == 200
        assert resp.data["code"] == 1000
        item = resp.data["data"]["effective"]["items"][0]
        assert item["enabled"] is False
        assert str(_("SMS service component is not installed")) in item["reasons"]

    def test_default_settings_endpoints_still_work(self, auth_client, settings):
        with override_settings(PACKAGE_DISABLE=[]):
            backends = auth_client.get("/api/settings/sms/backends")
            im = auth_client.get("/api/settings/notify/im?channel=feishu")

        assert backends.data["code"] == 1000
        assert {item["value"] for item in backends.data["data"]} >= {"alibaba"}
        assert im.data["code"] == 1000

    def test_sms_setting_serializer_degrade_on_empty_backend_enum(self, monkeypatch):
        from rest_framework import serializers

        from common.contracts import _NoSmsBackends
        from settings.serializers import sms as sms_serializer

        monkeypatch.setattr(sms_serializer, "BACKENDS", _NoSmsBackends())
        field = sms_serializer._sms_backend_field()
        assert not field.choices
        assert field.default is None
        assert field.allow_null is True

        class _Probe(serializers.Serializer):
            SMS_BACKEND = field

        probe = _Probe(data={})
        assert probe.is_valid(), probe.errors
        assert probe.validated_data["SMS_BACKEND"] is None


class TestAiAvailabilityWhenIntegrationsAbsent:
    def test_ai_not_configured_or_enabled(self, settings, monkeypatch):
        from ai.services.assistant import ai_config

        monkeypatch.setattr(ai_config, "profile_for", lambda purpose: None)
        monkeypatch.setattr(ai_config, "embedding_profile", lambda: None)
        settings.AI_ASSISTANT_ENABLED = True
        settings.AI_BASE_URL = "https://api.example.com/v1"
        settings.AI_API_KEY = "sk-test"
        settings.AI_MODEL = "gpt-test"
        settings.AI_NATIVE_TOOLS_ENABLED = True

        with override_settings(**INTEGRATIONS_OFF):
            assert ai_config.is_configured() is False
            assert ai_config.is_configured(ai_config.PURPOSE_EMBEDDING) is False
            assert ai_config.is_enabled() is False
            assert ai_config.embedding_enabled() is False
            assert ai_config.embedding_credentials() is None
            assert ai_config.native_tools_enabled() is False
            assert ai_config.assistant_availability() == (False, False)

    def test_default_ai_configured_from_settings(self, settings, monkeypatch):
        from ai.services.assistant import ai_config

        monkeypatch.setattr(ai_config, "profile_for", lambda purpose: None)
        settings.AI_ASSISTANT_ENABLED = True
        settings.AI_BASE_URL = "https://api.example.com/v1"
        settings.AI_API_KEY = "sk-test"
        settings.AI_MODEL = "gpt-test"

        with override_settings(PACKAGE_DISABLE=[]):
            assert ai_config.is_configured() is True
            assert ai_config.is_enabled() is True
            assert ai_config.assistant_availability() == (True, True)


class TestMfaSmsFactorWhenIntegrationsAbsent:
    def test_sms_factor_filtered_but_email_kept(self, settings, normal_user):
        from mfa.backends.email import EmailBackend
        from mfa.backends.sms import SmsBackend
        from mfa.services import get_login_mfa_methods, send_user_mfa_code

        settings.SECURITY_MFA_CONFIRM_BACKENDS = ["sms", "email"]
        settings.SECURITY_MFA_METHODS = []
        settings.SMS_ENABLED = True
        settings.EMAIL_ENABLED = True
        normal_user.phone = "13800138000"
        normal_user.email = "zhangsan@example.com"
        normal_user.save(update_fields=["phone", "email"])

        with override_settings(**INTEGRATIONS_OFF):
            assert SmsBackend.global_enabled() is False
            assert EmailBackend.global_enabled() is True
            methods = {item["name"] for item in get_login_mfa_methods(normal_user)}
            assert "sms" not in methods
            assert "email" in methods
            ok, msg = send_user_mfa_code(normal_user, "sms")
            assert ok is False
            assert str(msg)
            sent, detail = SmsBackend(normal_user).send_challenge()
            assert (sent, detail) == (False, str(_("SMS service component is not installed")))

    def test_default_sms_factor_available(self, settings, normal_user):
        from mfa.backends.sms import SmsBackend
        from mfa.services import get_login_mfa_methods

        settings.SECURITY_MFA_CONFIRM_BACKENDS = ["sms"]
        settings.SECURITY_MFA_METHODS = []
        settings.SMS_ENABLED = True
        normal_user.phone = "13800138000"
        normal_user.save(update_fields=["phone"])

        with override_settings(PACKAGE_DISABLE=[]):
            assert SmsBackend.global_enabled() is True
            assert "sms" in {item["name"] for item in get_login_mfa_methods(normal_user)}


class TestSmsSubmitWhenIntegrationsAbsent:
    def test_login_and_reset_reject_sms_submission(self, api_client, settings, monkeypatch):
        _enable_sms(settings)
        settings.SECURITY_LOGIN_BY_SMS_ENABLED = True
        settings.SECURITY_RESET_PASSWORD_BY_SMS_ENABLED = True
        monkeypatch.setattr(
            "identity.views.auth.login.verify_sms_email_code",
            lambda request, block, scenes=None: ("phone", "13800138000", "token"),
        )
        monkeypatch.setattr(
            "identity.views.auth.reset.verify_sms_email_code",
            lambda request, block, scenes=None: ("phone", "13800138000", "token"),
        )

        with override_settings(**INTEGRATIONS_OFF):
            login = api_client.post(
                "/api/identity/login/code",
                {"verify_token": "t", "verify_code": "123456"},
                format="json",
            )
            reset = api_client.post(
                "/api/identity/auth/reset",
                {"verify_token": "t", "verify_code": "123456"},
                format="json",
            )

        assert login.data["code"] == 1001
        assert reset.data["code"] == 1001


def _sms_effective_item() -> dict[str, Any]:
    from settings.services import build_setting_effective

    return build_setting_effective("sms")["items"][0]


def _bind_phone_effective_item() -> dict[str, Any]:
    from settings.services import build_setting_effective

    return build_setting_effective("security_bind_phone_auth")["items"][0]
