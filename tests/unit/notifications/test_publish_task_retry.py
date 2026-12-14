# -*- coding: utf-8 -*-
"""异步发布任务的重试与幂等守护。

回归点：``publish_task`` 无重试，异步发布遇到瞬时故障（数据库抖动 / 网络超时 /
broker 暂不可用）即彻底丢通知。现在只对这类异常做有界退避重试，并保证重试
不会产生重复站内信。
"""

from unittest import mock

import pytest
from django.db import OperationalError

from notifications.backends import BACKEND
from notifications.models import MessageContent
from notifications.notifications import TRANSIENT_PUBLISH_ERRORS, Message, publish_task

pytestmark = pytest.mark.django_db

PAYLOAD = {BACKEND.SITE_MSG: {"subject": "retry-subject", "message": "m"}}


@pytest.fixture
def retries(monkeypatch):
    """拦截统一退避重试，记录 (异常, 说明, 重试上限)。"""
    calls = []

    def _fake(task_self, exc, *, what, base_seconds=0, max_seconds=0, max_retries=0):
        calls.append({"exc": exc, "what": what, "max_retries": max_retries})
        return False

    monkeypatch.setattr("notifications.notifications.retry_or_log", _fake)
    return calls


class TestPublishTaskRetry:
    def test_transient_error_is_retried_with_bounded_attempts(self, normal_user, retries):
        with mock.patch.object(Message, "send_msg", side_effect=OperationalError("db down")):
            publish_task([normal_user.pk], PAYLOAD)

        assert len(retries) == 1
        assert isinstance(retries[0]["exc"], OperationalError)
        assert retries[0]["max_retries"] == 3
        assert "1 recipient" in retries[0]["what"]

    def test_transient_error_types_are_declared(self):
        """重试面收窄到瞬时故障类型（参数/渲染类异常不重试）。"""
        assert OperationalError in TRANSIENT_PUBLISH_ERRORS
        assert ValueError not in TRANSIENT_PUBLISH_ERRORS

    def test_non_transient_error_still_fails_fast(self, normal_user, retries):
        with mock.patch.object(Message, "send_msg", side_effect=AttributeError("bug")):
            with pytest.raises(AttributeError):
                publish_task([normal_user.pk], PAYLOAD)
        assert retries == []

    def test_retry_does_not_duplicate_site_messages(self, normal_user, retries, monkeypatch):
        """瞬时异常只从「收件人加载」阶段抛出（没有任何写入），重试不会重复落站内信。"""
        before = MessageContent.objects.count()
        monkeypatch.setattr(
            "notifications.notifications.get_users_by_pks", mock.Mock(side_effect=OperationalError("db down"))
        )

        publish_task([normal_user.pk], PAYLOAD)

        assert retries, "瞬时异常必须进入重试"
        assert MessageContent.objects.count() == before

    def test_happy_path_delivers_once_without_retry(self, normal_user, retries):
        publish_task([normal_user.pk], PAYLOAD)

        assert retries == []
        assert MessageContent.objects.filter(title="retry-subject").count() == 1
