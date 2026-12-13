# -*- coding: utf-8 -*-
"""登录唯一收口：全局登录开关对 complete_login 的所有调用方生效。"""

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory
from django.utils import timezone

from common.base.crypto import AESCipherV2
from identity.models import UserInfo
from identity.services.auth_login import complete_login
from identity.utils.auth import ValidateError, decrypt_submitted
from identity.utils.auth.block import check_is_block
from settings.utils.security import LoginIpBlockUtil

pytestmark = pytest.mark.django_db


def test_complete_login_rejects_when_login_disabled(monkeypatch):
    user = UserInfo.objects.create_user(username="gate-user", password="Test@123456")
    request = RequestFactory().post("/api/identity/login")
    monkeypatch.setattr(settings, "SECURITY_LOGIN_ACCESS_ENABLED", False)

    response = complete_login(request, user)

    assert response is not None
    assert response.data["code"] == 1001


@pytest.mark.parametrize("bad", ["x", "", "not-base64!!!"])
def test_decrypt_submitted_rejects_bad_ciphertext(bad):
    with pytest.raises(ValidateError):
        decrypt_submitted(bad, "token")


def test_decrypt_submitted_accepts_valid_ciphertext():
    ciphertext = AESCipherV2("token").encrypt(b"plain-value")
    assert decrypt_submitted(ciphertext, "token") == "plain-value"


def test_blocked_ip_check_does_not_extend_lock_window(settings):
    """已封锁 IP 的重复尝试不得累加计数/刷新封锁键。

    封锁键与计数键同 TTL：若每次被拒都调用 set_block_if_need，持续重试会让
    TTL 不断续期，共享出口 IP 永远解不开（提示的等待时间也就失效了）。
    """
    settings.SECURITY_LOGIN_IP_LIMIT_COUNT = 3
    settings.SECURITY_LOGIN_IP_LIMIT_TIME = 30
    ip = "10.9.0.1"
    util = LoginIpBlockUtil(ip)
    cache.set(util.block_key, timezone.now().isoformat(), 600)
    try:
        with pytest.raises(ValidateError):
            check_is_block("any-user", ip)

        assert util.is_block() is True
        assert cache.get(util.limit_key) is None, "封锁期内不得再累加 IP 失败计数"
    finally:
        util.clean_block_if_need()
