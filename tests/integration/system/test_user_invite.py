# -*- coding: utf-8 -*-
"""邀请开户与账号有效期测试。

口径钉死：

- 邀请发送 = 待激活（``invite_status=pending``）+ 密码不可用（登录被拒）+ 邮件含一次性链接；
  未配置邮件渠道（非 locmem/console 且 EMAIL_HOST 为空）时 fail-closed 返回可读错误；
- 激活 = 令牌一次性（激活即失效、复用返回「已激活」）、无效令牌不泄露原因、
  密码强度 / 泄露库 / 历史校验与注册 / 忘记密码同口径；
  密码传输与注册 / 忘记密码同契约：加密开关默认开启，客户端以邀请令牌原文为密钥
  提交 AES 密文，明文/错钥密文受控拒绝（不 500）；validate 响应回传 encrypted 标志；
- 账号有效期 = 到期登录拦截（``login_success`` 与密码过期同一拦截面）、
  到期前提醒（同日去重）、到期自动停用（is_active=False + 通知）。
"""

import datetime
from types import SimpleNamespace

import pytest
from django.conf import settings as dj_settings
from django.core import mail
from django.test import RequestFactory, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from common.base.crypto import AESCipherV2
from identity.models import UserInfo
from identity.services.auth_login import login_success
from identity.utils import account_expiry, user_invite
from identity.utils.account_expiry import disable_expired_accounts, is_account_expired, notify_expiring_accounts
from identity.utils.auth import ValidateError
from tests.unit.common.test_aes_cipher_v2 import _encrypt_v2

pytestmark = pytest.mark.django_db

USER_URL = "/api/identity/user"
ACCEPT_URL = "/api/identity/auth/invite/accept"
VALIDATE_URL = "/api/identity/auth/invite/validate"
NEW_PASSWORD = "Invite@2026Abc"
WEAK_PASSWORD = "123"


@pytest.fixture
def invited_user(db):
    return UserInfo.objects.create_user(username="invite_target", password="Old@123456", email="invite@example.com")


class TestSendInvite:
    def test_invite_marks_pending_and_sends_mail(self, auth_client, invited_user):
        resp = auth_client.post(f"{USER_URL}/{invited_user.pk}/invite", {}, format="json")
        assert resp.status_code == 200, resp.content
        assert resp.json()["code"] == 1000

        invited_user.refresh_from_db()
        assert invited_user.invite_status == UserInfo.InviteStatusChoices.PENDING
        assert invited_user.invited_time is not None
        assert invited_user.has_usable_password() is False  # 邀请态不可用密码 → 登录被拒

        assert len(mail.outbox) == 1
        assert "invite_target" in mail.outbox[0].body
        assert "/#/invite/accept?token=" in mail.outbox[0].body

    def test_invite_fail_closed_without_mail_channel(self, auth_client, invited_user, monkeypatch):
        monkeypatch.setattr(dj_settings, "EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
        monkeypatch.setattr(dj_settings, "EMAIL_HOST", "")
        resp = auth_client.post(f"{USER_URL}/{invited_user.pk}/invite", {}, format="json")
        assert resp.status_code == 200
        assert resp.json()["code"] == 1001
        invited_user.refresh_from_db()
        assert invited_user.invite_status == ""  # 未产生半邀请状态

    def test_invite_without_email_rejected_without_lockout(self, auth_client):
        target = UserInfo.objects.create_user(username="no_email", password="Old@123456")
        resp = auth_client.post(f"{USER_URL}/{target.pk}/invite", {}, format="json")
        assert resp.status_code == 200
        assert resp.json()["code"] == 1001
        target.refresh_from_db()
        assert target.invite_status == ""
        assert target.has_usable_password() is True

    def test_invited_account_cannot_login_with_old_password(self, auth_client, invited_user):
        from django.contrib.auth import authenticate

        auth_client.post(f"{USER_URL}/{invited_user.pk}/invite", {}, format="json")
        assert authenticate(username="invite_target", password="Old@123456") is None


class TestCreateWithInvite:
    """创建即邀请（遗留收口）：``POST /user`` 带 ``invite=true`` 一步完成邀请开户。"""

    def test_create_with_invite_marks_pending_and_sends_mail(self, auth_client):
        payload = {
            "username": "created_invite",
            "nickname": "一步邀请",
            "email": "created_invite@example.com",
            "invite": True,
        }
        resp = auth_client.post(USER_URL, payload, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["code"] == 1000, resp.data

        user = UserInfo.objects.get(username="created_invite")
        assert user.invite_status == UserInfo.InviteStatusChoices.PENDING
        assert user.invited_time is not None
        assert user.has_usable_password() is False  # 邀请态不可用密码 → 登录被拒
        assert resp.data["data"]["invite_status"]["value"] == "pending"
        assert len(mail.outbox) == 1
        assert "/#/invite/accept?token=" in mail.outbox[0].body

    def test_create_with_invite_ignores_submitted_password(self, auth_client):
        """邀请模式下提交的密码一律忽略（最终密码只能由被邀请人自行设置）。"""
        payload = {
            "username": "created_invite2",
            "password": "Whatever@123456",
            "email": "created_invite2@example.com",
            "invite": True,
        }
        resp = auth_client.post(USER_URL, payload, format="json")
        assert resp.data["code"] == 1000, resp.data
        user = UserInfo.objects.get(username="created_invite2")
        assert user.has_usable_password() is False
        assert user.check_password("Whatever@123456") is False

    def test_create_without_invite_still_requires_password(self, auth_client):
        resp = auth_client.post(USER_URL, {"username": "plain_user"}, format="json")
        assert resp.data["code"] != 1000, resp.data
        assert not UserInfo.objects.filter(username="plain_user").exists()

    def test_create_with_invite_fail_closed_without_mail_channel(self, auth_client, monkeypatch):
        """邮件渠道不可用时不创建（避免「收不到邀请又无法登录」的死号）。"""
        monkeypatch.setattr(dj_settings, "EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
        monkeypatch.setattr(dj_settings, "EMAIL_HOST", "")
        resp = auth_client.post(USER_URL, {"username": "no_channel", "invite": True}, format="json")
        assert resp.data["code"] == 1001
        assert not UserInfo.objects.filter(username="no_channel").exists()

    def test_create_with_invite_requires_invite_permission(self, auth_client, monkeypatch):
        """创建即邀请需同时具备邀请权限点（invite:SystemUser），否则 403 且不创建。"""
        monkeypatch.setattr("identity.views.admin.user.user_has_permission", lambda *args, **kwargs: False)
        resp = auth_client.post(
            USER_URL, {"username": "no_perm", "email": "no_perm@example.com", "invite": True}, format="json"
        )
        assert resp.status_code == 403
        assert not UserInfo.objects.filter(username="no_perm").exists()


class TestInviteLinkHostFallback:
    """未配置 WEB_SITE_URL 时，仅 ALLOWED_HOSTS 校验通过的 Host 可用于邀请链接。"""

    @staticmethod
    def _request(host):
        return RequestFactory().get("/api/identity/user/1/invite", HTTP_HOST=host)

    def test_forged_host_rejected(self, monkeypatch):
        monkeypatch.setattr(user_invite, "SysConfig", SimpleNamespace(WEB_SITE_URL=""))
        with override_settings(ALLOWED_HOSTS=["good.example.com"]):
            with pytest.raises(ValidationError, match="WEB_SITE_URL"):
                user_invite.invite_link("tok", self._request("evil.example.com"))

    def test_allowed_host_used(self, monkeypatch):
        monkeypatch.setattr(user_invite, "SysConfig", SimpleNamespace(WEB_SITE_URL=""))
        with override_settings(ALLOWED_HOSTS=["good.example.com"]):
            link = user_invite.invite_link("tok", self._request("good.example.com"))
        assert link.startswith("http://good.example.com/#/invite/accept?token=tok")

    def test_configured_site_url_ignores_request_host(self, monkeypatch):
        monkeypatch.setattr(user_invite, "SysConfig", SimpleNamespace(WEB_SITE_URL="https://xadmin.example.com"))
        # 即便请求 Host 不在 ALLOWED_HOSTS，配置了站点地址也不应看请求 Host
        with override_settings(ALLOWED_HOSTS=["good.example.com"]):
            link = user_invite.invite_link("tok", self._request("evil.example.com"))
        assert link.startswith("https://xadmin.example.com/#/invite/accept?token=tok")

    def test_send_invite_does_not_mark_pending_when_host_rejected(self, invited_user, monkeypatch):
        """Host 校验失败必须先于落库：不能留下「待激活且收不到邮件」的死号。"""
        monkeypatch.setattr(user_invite, "SysConfig", SimpleNamespace(WEB_SITE_URL=""))
        with override_settings(ALLOWED_HOSTS=["good.example.com"]):
            with pytest.raises(ValidationError, match="WEB_SITE_URL"):
                user_invite.send_invite(invited_user, self._request("evil.example.com"))
        invited_user.refresh_from_db()
        assert invited_user.invite_status == ""


class TestAcceptInvite:
    @pytest.fixture(autouse=True)
    def _captcha_ok(self, monkeypatch):
        monkeypatch.setattr("captcha.services.InteractiveCaptcha.consume_ticket", lambda self, *args, **kwargs: True)

    def test_accept_requires_server_captcha(self, api_client, invited_user, monkeypatch):
        monkeypatch.setattr("captcha.services.InteractiveCaptcha.consume_ticket", lambda self, *args, **kwargs: False)
        token = user_invite.send_invite(invited_user)
        payload = {"token": token, "password": "Invite@2026Abc", "captcha_ticket": "bad"}
        resp = api_client.post(ACCEPT_URL, payload, format="json")
        assert resp.status_code == 400

    @staticmethod
    def _accept(api_client, token, password, *, encrypt=True):
        """默认按生产契约提交密文：密钥 = 邀请令牌原文（与 register/reset 同库同参序）。

        ``AESCipherV2.encrypt`` 按 bytes 入参打包（服务端侧只消费解密），
        前端 crypto-es 旧格式回退即此形态。
        """
        payload = {
            "token": token,
            "password": AESCipherV2(token).encrypt(password.encode("utf-8")).decode() if encrypt else password,
            "captcha_ticket": "test-ticket",
        }
        return api_client.post(ACCEPT_URL, payload, format="json")

    def test_accept_flow_and_token_single_use(self, api_client, auth_client, invited_user):
        token = user_invite.send_invite(invited_user)

        resp = api_client.get(VALIDATE_URL, {"token": token})
        assert resp.json()["data"]["state"] == "pending"
        assert resp.json()["data"]["username"] == "invite_target"
        assert resp.json()["data"]["encrypted"] is True  # 默认开启：前端须以令牌为密钥加密提交

        resp = self._accept(api_client, token, NEW_PASSWORD)
        assert resp.status_code == 200, resp.content
        assert resp.json()["code"] == 1000
        invited_user.refresh_from_db()
        assert invited_user.invite_status == UserInfo.InviteStatusChoices.ACCEPTED
        assert invited_user.check_password(NEW_PASSWORD)

        # 令牌一次性：激活后复用返回「已激活」，且不再改写密码
        resp = self._accept(api_client, token, "Another@2026Xyz")
        assert resp.json()["code"] == 1002
        invited_user.refresh_from_db()
        assert invited_user.check_password(NEW_PASSWORD)

    def test_invalid_token_rejected(self, api_client):
        resp = api_client.post(
            ACCEPT_URL,
            {"token": "not-a-token", "password": NEW_PASSWORD, "captcha_ticket": "test-ticket"},
            format="json",
        )
        assert resp.json()["code"] == 1001

    def test_weak_password_rejected(self, api_client, invited_user):
        token = user_invite.send_invite(invited_user)
        resp = self._accept(api_client, token, WEAK_PASSWORD)
        assert resp.json()["code"] == 1003
        invited_user.refresh_from_db()
        assert invited_user.invite_status == UserInfo.InviteStatusChoices.PENDING

    def test_leaked_password_rejected(self, api_client, invited_user, monkeypatch):
        # 消费方经 settings.contracts 契约面导入，patch 契约出口以覆盖实际调用链
        monkeypatch.setattr("settings.contracts.check_leak_password", lambda password: True)
        token = user_invite.send_invite(invited_user)
        resp = self._accept(api_client, token, NEW_PASSWORD)
        assert resp.json()["code"] == 1003

    def test_plaintext_rejected_when_encryption_enabled(self, api_client, invited_user):
        """开关默认开启：明文提交解密必然失败，受控拒绝（非 500、密码不落库）。"""
        token = user_invite.send_invite(invited_user)
        resp = api_client.post(
            ACCEPT_URL,
            {"token": token, "password": NEW_PASSWORD, "captcha_ticket": "test-ticket"},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert resp.json()["code"] == 1003
        assert any(k in str(resp.json()["detail"]) for k in ("decrypt", "解密"))
        invited_user.refresh_from_db()
        assert invited_user.invite_status == UserInfo.InviteStatusChoices.PENDING
        assert invited_user.has_usable_password() is False

    def test_wrong_key_ciphertext_rejected(self, api_client, invited_user):
        """密钥不符的密文（GCM 认证失败解密为空）：同受控拒绝口径，非 500。"""
        token = user_invite.send_invite(invited_user)
        resp = api_client.post(
            ACCEPT_URL,
            {
                "token": token,
                "password": _encrypt_v2("other-token", NEW_PASSWORD),
                "captcha_ticket": "test-ticket",
            },
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert resp.json()["code"] == 1003
        assert any(k in str(resp.json()["detail"]) for k in ("decrypt", "解密"))
        invited_user.refresh_from_db()
        assert invited_user.invite_status == UserInfo.InviteStatusChoices.PENDING

    def test_plaintext_accepted_when_encryption_disabled(self, api_client, invited_user, settings):
        """开关关闭（脚本/E2E 等按明文提交的场景）：明文可用。"""
        settings.SECURITY_INVITE_ENCRYPTED_ENABLED = False
        token = user_invite.send_invite(invited_user)
        resp = self._accept(api_client, token, NEW_PASSWORD, encrypt=False)
        assert resp.status_code == 200, resp.content
        assert resp.json()["code"] == 1000, resp.data
        invited_user.refresh_from_db()
        assert invited_user.check_password(NEW_PASSWORD)

    def test_validate_reports_encrypted_flag(self, api_client, invited_user, settings):
        """validate 响应回传 encrypted 标志（前端据此决定是否加密提交）。"""
        token = user_invite.send_invite(invited_user)
        resp = api_client.get(VALIDATE_URL, {"token": token})
        assert resp.json()["data"]["encrypted"] is True
        settings.SECURITY_INVITE_ENCRYPTED_ENABLED = False
        resp = api_client.get(VALIDATE_URL, {"token": token})
        assert resp.json()["data"]["encrypted"] is False


class TestAccountExpiry:
    def test_login_blocked_when_expired(self, invited_user):
        invited_user.date_expired = timezone.now() - datetime.timedelta(days=1)
        invited_user.save(update_fields=["date_expired"])
        assert is_account_expired(invited_user) is True
        with pytest.raises(ValidateError):
            login_success(SimpleNamespace(), invited_user)

    def test_not_expired_without_or_future_date(self, invited_user):
        assert is_account_expired(invited_user) is False  # 空 = 永不过期
        invited_user.date_expired = timezone.now() + datetime.timedelta(days=30)
        invited_user.save(update_fields=["date_expired"])
        assert is_account_expired(invited_user) is False

    def test_notify_expiring_accounts_daily_once(self, invited_user):
        invited_user.date_expired = timezone.now() + datetime.timedelta(days=3)
        invited_user.save(update_fields=["date_expired"])

        assert notify_expiring_accounts() == 1
        assert len(mail.outbox) == 1
        # 同一天重复执行不重复打扰（cache.add 去重）
        assert notify_expiring_accounts() == 0

    def test_notify_disabled_when_remind_days_zero(self, invited_user, monkeypatch):
        invited_user.date_expired = timezone.now() + datetime.timedelta(days=3)
        invited_user.save(update_fields=["date_expired"])
        monkeypatch.setattr(account_expiry, "remind_days", lambda: 0)
        assert notify_expiring_accounts() == 0

    def test_disable_expired_accounts(self, invited_user):
        invited_user.date_expired = timezone.now() - datetime.timedelta(hours=1)
        invited_user.save(update_fields=["date_expired"])

        assert disable_expired_accounts() == 1
        invited_user.refresh_from_db()
        assert invited_user.is_active is False
        assert len(mail.outbox) == 1  # 到期通知（站内信 + 邮件）

    def test_expire_job_registration(self):
        import system.tasks  # noqa: F401 —— 显式导入触发周期任务注册（celery autodiscover 同口径）
        from common.celery.decorator import _need_registered_period_tasks

        names = set()
        for item in _need_registered_period_tasks:
            names.update(item.keys())
        assert "system.tasks.account_expiry_job" in names
