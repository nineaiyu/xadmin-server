# -*- coding: utf-8 -*-
"""「全部已读」的作用域与边界：与列表可见域同一口径，但不放大写权限。

列表页（已读消息公告）对管理员展示全部接收记录；若 all-read 一律只按本人过滤，
管理页上的「全部已读」点了等于没点。这里锁定：超管作用于列表可见行，普通用户
仍只回写自己。
"""

import pytest

from notifications.models import MessageContent, MessageUserRead

pytestmark = pytest.mark.django_db

ALL_READ_URL = "/api/notifications/user-read-messages/all-read"
ALL_READ_PATH = "api/notifications/user-read-messages/all-read$"
USER = MessageContent.NoticeChoices.USER


def _private_notice(title, *users):
    notice = MessageContent.objects.create(title=title, message="m", notice_type=USER, publish=True)
    for user in users:
        notice.notice_user.add(user)
    return notice


def _grant_all_read(role, menu_factory):
    from system.models import Menu

    menu = Menu.objects.filter(name="allRead:SystemNoticeRead").first() or menu_factory(
        "allRead:SystemNoticeRead", path=ALL_READ_PATH, method="PATCH"
    )
    role.menu.add(menu)


class TestAllReadScope:
    def test_superuser_marks_every_visible_row(self, auth_client, superuser, normal_user):
        mine = _private_notice("all-read-mine", superuser)
        other = _private_notice("all-read-other", normal_user)

        resp = auth_client.patch(ALL_READ_URL, {}, format="json")

        assert resp.status_code == 200, resp.data
        assert resp.data["data"]["updated"] == 2
        assert MessageUserRead.objects.get(owner=superuser, notice=mine).unread is False
        assert MessageUserRead.objects.get(owner=normal_user, notice=other).unread is False

    def test_superuser_respects_list_filters(self, auth_client, superuser, normal_user):
        """作用域 = 当前筛选结果：带筛选时只处理命中的行。"""
        mine = _private_notice("filtered-mine", superuser)
        other = _private_notice("filtered-other", normal_user)

        resp = auth_client.patch(f"{ALL_READ_URL}?notice_id={other.pk}", {}, format="json")

        assert resp.data["data"]["updated"] == 1
        assert MessageUserRead.objects.get(owner=normal_user, notice=other).unread is False
        assert MessageUserRead.objects.get(owner=superuser, notice=mine).unread is True

    def test_normal_user_only_marks_own_rows(self, api_client, normal_user, superuser, role, menu_factory, settings):
        """普通角色拿到权限码后仍不得代他人标记（行级可见 ≠ 可代写）。"""
        settings.PERMISSION_DATA_ENABLED = False
        _grant_all_read(role, menu_factory)
        mine = _private_notice("own-notice", normal_user)
        other = _private_notice("other-notice", superuser)

        api_client.force_authenticate(user=normal_user)
        resp = api_client.patch(ALL_READ_URL, {}, format="json")

        assert resp.status_code == 200, resp.data
        assert resp.data["data"]["updated"] == 1
        assert MessageUserRead.objects.get(owner=normal_user, notice=mine).unread is False
        assert MessageUserRead.objects.get(owner=superuser, notice=other).unread is True

    def test_all_read_requires_permission(self, api_client, normal_user):
        api_client.force_authenticate(user=normal_user)
        assert api_client.patch(ALL_READ_URL, {}, format="json").status_code == 403

    def test_announcement_rows_are_left_untouched(self, auth_client, superuser):
        """公告族不持久化已读：its 接收行按「移除」语义单独处置。"""
        announcement = MessageContent.objects.create(
            title="announcement", message="m", notice_type=MessageContent.NoticeChoices.NOTICE, publish=True
        )
        MessageUserRead.objects.create(owner=superuser, notice=announcement, unread=False)

        resp = auth_client.patch(ALL_READ_URL, {}, format="json")

        assert resp.data["data"]["updated"] == 0
        assert MessageUserRead.objects.filter(owner=superuser, notice=announcement).exists()
