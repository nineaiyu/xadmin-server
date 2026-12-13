# -*- coding: utf-8 -*-
"""MFA 验证后端单元测试：sms / email / otp / passkey / 抽象基类 / 注册表策略。

 盲区收口：mfa app 此前未纳入覆盖率测量（.coveragerc source 缺失）
本文件补齐各后端 challenge / check_code / 策略分支的缺口。
"""

import json
from types import SimpleNamespace

import pyotp
import pytest
from django.utils.translation import gettext_lazy as _
from rest_framework.test import APIRequestFactory

from identity.models import UserPasskey
from integrations.sdk.sms.exceptions import CodeError, CodeExpired, CodeSendOverRate
from mfa.backends import get_backend, get_enabled_backends, get_user_mfa_policy
from mfa.backends.base import BaseMFA
from mfa.backends.email import EmailBackend
from mfa.backends.otp import OtpBackend
from mfa.backends.passkey import PasskeyBackend
from mfa.backends.sms import SmsBackend
from mfa.cache import UsedOtpCodeCache

pytestmark = pytest.mark.django_db


def make_util_cls(send_error=None, verify_error=None):
    """构造 SendAndVerifyCodeUtil 替身：记录构造入参，按预设抛错。"""

    class _Util:
        calls = []

        def __init__(self, target, code=None, backend=None, subject=None, message=None):
            self.calls.append({"target": target, "backend": backend, "code": code})

        def gen_and_send_async(self):
            if send_error is not None:
                raise send_error

        def verify(self, code):
            if verify_error is not None:
                raise verify_error

    return _Util


class TestSmsBackend:
    def test_global_enabled_requires_backend_and_sms_enabled(self, settings):
        settings.SECURITY_MFA_CONFIRM_BACKENDS = ["sms"]
        settings.SMS_ENABLED = True
        assert SmsBackend.global_enabled() is True
        settings.SMS_ENABLED = False
        assert SmsBackend.global_enabled() is False

    def test_is_active_requires_phone(self):
        assert SmsBackend(SimpleNamespace(phone="+8613800138000")).is_active() is True
        assert SmsBackend(SimpleNamespace(phone="")).is_active() is False

    def test_send_challenge_success(self, monkeypatch):
        util = make_util_cls()
        monkeypatch.setattr("mfa.backends.sms.SendAndVerifyCodeUtil", util)
        ok, err = SmsBackend(SimpleNamespace(phone="+8613800138000")).send_challenge()
        assert (ok, err) == (True, "")
        assert util.calls[0]["target"] == "+8613800138000"
        assert util.calls[0]["backend"] == "sms"

    def test_send_challenge_over_rate(self, monkeypatch):
        util = make_util_cls(send_error=CodeSendOverRate(60))
        monkeypatch.setattr("mfa.backends.sms.SendAndVerifyCodeUtil", util)
        ok, err = SmsBackend(SimpleNamespace(phone="+8613800138000")).send_challenge()
        assert ok is False
        assert "60" in err

    def test_check_code_paths(self, monkeypatch):
        user = SimpleNamespace(phone="+8613800138000")
        util = make_util_cls()
        monkeypatch.setattr("mfa.backends.sms.SendAndVerifyCodeUtil", util)
        assert SmsBackend(user).check_code("123456") == (True, "")

        util = make_util_cls(verify_error=CodeExpired())
        monkeypatch.setattr("mfa.backends.sms.SendAndVerifyCodeUtil", util)
        ok, err = SmsBackend(user).check_code("123456")
        assert (ok, err) == (False, str(CodeExpired.default_detail))

        util = make_util_cls(verify_error=CodeError())
        monkeypatch.setattr("mfa.backends.sms.SendAndVerifyCodeUtil", util)
        ok, err = SmsBackend(user).check_code("123456")
        assert (ok, err) == (False, str(CodeError.default_detail))


class TestEmailBackend:
    def test_global_enabled_requires_backend_and_email_enabled(self, settings):
        settings.SECURITY_MFA_CONFIRM_BACKENDS = ["email"]
        settings.EMAIL_ENABLED = True
        assert EmailBackend.global_enabled() is True
        settings.EMAIL_ENABLED = False
        assert EmailBackend.global_enabled() is False

    def test_is_active_requires_email(self):
        assert EmailBackend(SimpleNamespace(email="u@test.local")).is_active() is True
        assert EmailBackend(SimpleNamespace(email="")).is_active() is False

    def test_send_challenge_success_and_over_rate(self, monkeypatch):
        user = SimpleNamespace(email="u@test.local", username="u")
        util = make_util_cls()
        monkeypatch.setattr("mfa.backends.email.SendAndVerifyCodeUtil", util)
        assert EmailBackend(user).send_challenge() == (True, "")
        assert util.calls[0]["target"] == "u@test.local"

        util = make_util_cls(send_error=CodeSendOverRate(30))
        monkeypatch.setattr("mfa.backends.email.SendAndVerifyCodeUtil", util)
        ok, err = EmailBackend(user).send_challenge()
        assert ok is False
        assert "30" in err

    def test_check_code_paths(self, monkeypatch):
        user = SimpleNamespace(email="u@test.local")
        util = make_util_cls()
        monkeypatch.setattr("mfa.backends.email.SendAndVerifyCodeUtil", util)
        assert EmailBackend(user).check_code("123456") == (True, "")

        util = make_util_cls(verify_error=CodeExpired())
        monkeypatch.setattr("mfa.backends.email.SendAndVerifyCodeUtil", util)
        assert EmailBackend(user).check_code("123456") == (False, str(CodeExpired.default_detail))

        util = make_util_cls(verify_error=CodeError())
        monkeypatch.setattr("mfa.backends.email.SendAndVerifyCodeUtil", util)
        assert EmailBackend(user).check_code("123456") == (False, str(CodeError.default_detail))


class TestOtpBackend:
    def test_unbound_user_rejected(self, normal_user):
        backend = OtpBackend(normal_user)
        assert backend.is_active() is False
        ok, err = backend.check_code("000000")
        assert ok is False
        assert err == str(_("OTP is not bound"))

    def test_check_code_success_then_replay_rejected(self, normal_user):
        normal_user.otp_secret_key = pyotp.random_base32()
        normal_user.save(update_fields=["otp_secret_key"])
        backend = OtpBackend(normal_user)
        assert backend.is_active() is True

        code = pyotp.TOTP(normal_user.otp_secret_key).now()
        assert backend.check_code(code) == (True, "")
        # 同一动态码在防重放窗口内只允许使用一次
        ok, err = backend.check_code(code)
        assert ok is False
        assert err == str(_("The verification code has already been used"))

    def test_check_code_wrong_code(self, normal_user):
        normal_user.otp_secret_key = pyotp.random_base32()
        normal_user.save(update_fields=["otp_secret_key"])
        current = pyotp.TOTP(normal_user.otp_secret_key).now()
        wrong = next(c for c in ("000000", "111111", "222222") if c != current)
        ok, err = OtpBackend(normal_user).check_code(wrong)
        assert ok is False
        assert err == str(_("The OTP verification code is incorrect"))


class TestPasskeyBackend:
    @staticmethod
    def _request():
        return APIRequestFactory().get("/")

    def test_is_active_guards(self, normal_user):
        assert PasskeyBackend(normal_user).is_active() is False

        class _NoPk:
            pk = None

        assert PasskeyBackend(_NoPk()).is_active() is False

        class _Broken:
            pk = 1

            @property
            def passkeys(self):
                raise RuntimeError("boom")

        assert PasskeyBackend(_Broken()).is_active() is False

    def test_check_code_invalid_payloads(self, normal_user):
        backend = PasskeyBackend(normal_user, request=self._request())
        assert backend.check_code("{not-json") == (False, str(_("Invalid passkey data")))
        assert backend.check_code({"foo": "bar"}) == (False, str(_("Invalid passkey data")))
        assert backend.check_code(json.dumps({"credential_id": "missing"})) == (
            False,
            str(_("This passkey is not bound to the current account")),
        )

    def test_check_code_json_scalar_payload_normalized(self, normal_user):
        """JSON 标量（数字/字符串/布尔）不是断言对象：归一为可读失败，不抛 500。"""
        backend = PasskeyBackend(normal_user, request=self._request())
        for code in ("123456", '"abc"', "true", "null", "[]"):
            assert backend.check_code(code) == (False, str(_("Invalid passkey data")))

    def test_check_code_verify_value_error(self, normal_user, monkeypatch):
        UserPasskey.objects.create(user=normal_user, creator=normal_user, credential_id="cred-1", public_key=b"\x00")

        def raise_value_error(**kwargs):
            raise ValueError("bad signature")

        monkeypatch.setattr("identity.utils.webauthn.verify_assertion", raise_value_error)
        ok, err = PasskeyBackend(normal_user, request=self._request()).check_code(
            json.dumps({"credential_id": "cred-1"})
        )
        assert (ok, err) == (False, "bad signature")

    def test_check_code_unexpected_error_normalized(self, normal_user, monkeypatch):
        UserPasskey.objects.create(user=normal_user, creator=normal_user, credential_id="cred-2", public_key=b"\x00")

        def raise_runtime_error(**kwargs):
            raise RuntimeError("kaboom")

        monkeypatch.setattr("identity.utils.webauthn.verify_assertion", raise_runtime_error)
        ok, err = PasskeyBackend(normal_user, request=self._request()).check_code(
            json.dumps({"credential_id": "cred-2"})
        )
        assert ok is False
        assert err == str(_("Passkey verification failed"))


class TestBaseMFADefaults:
    def test_defaults(self):
        class _Minimal(BaseMFA):
            name = "minimal"

            def check_code(self, code):
                return True, ""

        assert _Minimal.global_enabled() is True
        backend = _Minimal(SimpleNamespace())
        assert backend.is_active() is True
        ok, err = backend.send_challenge()
        assert ok is False
        assert err


class TestBackendRegistry:
    def test_policy_for_none_user(self):
        assert get_user_mfa_policy(None) == {"methods": None, "mfa_required": False}

    def test_policy_includes_department_roles(self, db):
        """部门挂角色同样参与 MFA 强制与方式收窄。"""
        from identity.models import DeptInfo, UserInfo, UserRole

        role = UserRole.objects.create(name="部门 MFA", code="dept_mfa", mfa_required=True, allowed_mfa_types=["otp"])
        dept = DeptInfo.objects.create(name="MFA 部门", code="mfa_dept")
        dept.roles.add(role)
        user = UserInfo.objects.create_user(username="dept_mfa_user", password="Test@123456", dept=dept)

        policy = get_user_mfa_policy(user)
        assert policy["mfa_required"] is True
        assert policy["methods"] == {"otp"}

    def test_enabled_backends_loads_policy_once(self, normal_user, monkeypatch):
        """一次方法列表只算一次策略：逐后端不得重复查角色。"""
        from mfa import backends

        calls = []
        original = backends.get_user_mfa_policy
        monkeypatch.setattr(
            backends,
            "get_user_mfa_policy",
            lambda user: calls.append(user) or original(user),
        )
        backends.get_enabled_backends(normal_user)
        assert len(calls) == 1

    def test_policy_fails_closed_on_role_query_failure(self):
        class _BrokenRoles:
            pk = 1

            @property
            def roles(self):
                raise RuntimeError("boom")

        policy = get_user_mfa_policy(_BrokenRoles())
        # 角色策略不可读 → 全部方式禁用（空集），绝不回退为「不限制」
        assert policy["methods"] == set()
        assert policy["mfa_required"] is False
        assert get_enabled_backends(_BrokenRoles()) == []

    def test_get_backend_blocked_by_method_policy(self, normal_user, settings):
        settings.SECURITY_MFA_CONFIRM_BACKENDS = ["otp", "email"]
        settings.SECURITY_MFA_METHODS = ["email"]
        settings.EMAIL_ENABLED = True
        # 全局方式白名单收窄为 email，otp 即使在启用后端名单里也不可用
        assert get_backend(normal_user, "otp") is None


class TestOtpReplayProtection:
    """OTP 防重放（open 重新开启链路走 check_code，守护同码二用被拒）。"""

    def test_same_code_consumed_once(self, normal_user):
        import pyotp

        from mfa.backends.otp import OtpBackend

        secret = pyotp.random_base32()
        normal_user.otp_secret_key = secret
        normal_user.save(update_fields=["otp_secret_key"])
        code = pyotp.TOTP(secret).now()
        backend = OtpBackend(normal_user)
        assert backend.check_code(code) == (True, "")
        # 同码二用被拒（文案随 locale，只断言结果）
        assert backend.check_code(code)[0] is False

    def test_failed_attempt_does_not_consume_valid_code(self, normal_user):
        import pyotp

        from mfa.backends.otp import OtpBackend

        normal_user.otp_secret_key = pyotp.random_base32()
        normal_user.save(update_fields=["otp_secret_key"])
        backend = OtpBackend(normal_user)
        # 验码失败自动释放占位：错码不烧掉当前窗口的有效码
        assert backend.check_code("000000")[0] is False
        code = pyotp.TOTP(normal_user.otp_secret_key).now()
        assert backend.check_code(code) == (True, "")


class TestOtpReplayPlaceholderTtl:
    """防重放占位 TTL 必须覆盖动态码的真实可接受区间（±VALID_WINDOW 个周期）。"""

    def test_default_window_keeps_floor(self, settings):
        settings.SECURITY_MFA_OTP_VALID_WINDOW = 1
        assert UsedOtpCodeCache(SimpleNamespace(pk=1), "123456").timeout == 90

    def test_timeout_covers_widened_window(self, settings):
        # 窗口放大到 3 时同一码可在 (2*3+1)*30 = 210 秒内被接受，占位须同步延长
        settings.SECURITY_MFA_OTP_VALID_WINDOW = 3
        assert UsedOtpCodeCache(SimpleNamespace(pk=1), "123456").timeout == 210

    def test_zero_window_falls_back_to_floor(self, settings):
        settings.SECURITY_MFA_OTP_VALID_WINDOW = 0
        assert UsedOtpCodeCache(SimpleNamespace(pk=1), "123456").timeout == 90
