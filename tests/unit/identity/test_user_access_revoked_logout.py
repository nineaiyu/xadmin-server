# -*- coding: utf-8 -*-
"""用户访问权收回（禁用 / 软删除）后的会话失效回归。

HTTP 认证每次请求都会复核 is_active / 软删除，但已建立的 WebSocket 长连接不会
因后续请求而断开；禁用或删除用户时必须同时让会话离线并推送下线。
"""

import pytest

from identity.models import UserInfo, UserSession

pytestmark = pytest.mark.django_db


def _online_session(user):
    return UserSession.objects.create(creator=user, channel_name="")


def test_disabled_user_sessions_are_revoked(django_capture_on_commit_callbacks):
    user = UserInfo.objects.create_user(username="revoked-by-disable", password="Test@123456")
    session = _online_session(user)

    user.is_active = False
    with django_capture_on_commit_callbacks(execute=True):
        user.save(update_fields=["is_active"])

    session.refresh_from_db()
    assert session.status == UserSession.Status.OFFLINE


def test_soft_deleted_user_sessions_are_revoked(django_capture_on_commit_callbacks):
    user = UserInfo.objects.create_user(username="revoked-by-delete", password="Test@123456")
    session = _online_session(user)

    with django_capture_on_commit_callbacks(execute=True):
        user.delete()

    session.refresh_from_db()
    assert session.status == UserSession.Status.OFFLINE
