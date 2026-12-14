# -*- coding: utf-8 -*-
"""系统消息订阅行缺失时的运行期自愈。

回归点：``SystemMessage.publish`` 直接 ``SystemMsgSubscription.objects.get()``，
订阅行缺失（迁移未跑到 / 种子未复灌）时 ``DoesNotExist`` 冒泡打断业务调用方，
通知本身也彻底丢失。现在缺失即补建，并复用 ``post_insert_to_db`` 初始化钩子。
"""

import pytest

from notifications.backends import BACKEND
from notifications.models import MessageContent, SystemMsgSubscription
from notifications.notifications import SystemMessage

pytestmark = pytest.mark.django_db


class _HealNotice(SystemMessage):
    """订阅初始化钩子会补齐超管收件人的系统消息。"""

    category = "Mock"
    category_label = "Mock"
    message_type_label = "Mock notice"

    def get_common_msg(self):
        return {"subject": "heal-subject", "message": "<b>heal</b>"}

    @classmethod
    def post_insert_to_db(cls, subscription):
        from identity.services import get_active_superuser_queryset

        subscription.users.add(*get_active_superuser_queryset())
        subscription.receive_backends = [BACKEND.SITE_MSG]
        subscription.save()


class _BareNotice(SystemMessage):
    """无初始化钩子的系统消息：补建后没有收件人。"""

    category = "Mock"
    category_label = "Mock"
    message_type_label = "Mock notice"

    def get_common_msg(self):
        return {"subject": "bare-subject", "message": "<b>bare</b>"}


class TestSystemSubscriptionSelfHeal:
    def test_missing_subscription_is_created_and_initialized(self, superuser):
        assert not SystemMsgSubscription.objects.filter(message_type="_HealNotice").exists()

        _HealNotice().publish()

        subscription = SystemMsgSubscription.objects.get(message_type="_HealNotice")
        assert list(subscription.users.values_list("pk", flat=True)) == [superuser.pk]
        assert subscription.receive_backends == [BACKEND.SITE_MSG]
        content = MessageContent.objects.get(title="heal-subject")
        assert list(content.notice_user.values_list("pk", flat=True)) == [superuser.pk]

    def test_missing_subscription_without_recipients_does_not_raise(self, caplog):
        """旧实现抛 DoesNotExist；现在只告警「无接收人」并保留补建出的订阅行。"""
        _BareNotice().publish()

        assert SystemMsgSubscription.objects.filter(message_type="_BareNotice").exists()
        assert not MessageContent.objects.filter(title="bare-subject").exists()
        assert any("No receive users found" in record.getMessage() for record in caplog.records)

    def test_init_hook_failure_does_not_break_publish(self):
        """初始化钩子自身异常只告警：订阅行已落库，发布链路继续（此处无收件人）。"""

        class _BrokenHookNotice(_BareNotice):
            @classmethod
            def post_insert_to_db(cls, subscription):
                raise RuntimeError("hook boom")

        _BrokenHookNotice().publish()

        assert SystemMsgSubscription.objects.filter(message_type="_BrokenHookNotice").exists()

    def test_existing_subscription_is_reused(self, superuser):
        sub = SystemMsgSubscription.objects.create(message_type="_HealNotice", receive_backends=["site_msg"])
        sub.users.add(superuser)

        message = _HealNotice()
        assert message.get_subscription().pk == sub.pk
        # 仅一次查询命中既有行：不重复执行初始化钩子（否则会二次写入渠道配置）
        assert SystemMsgSubscription.objects.filter(message_type="_HealNotice").count() == 1
