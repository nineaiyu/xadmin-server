# -*- coding: utf-8 -*-
"""公告/通知扇出判定：仅「新建」或「publish 由 False→True」才推送。

回归点：旧实现 post_save 无 created / 状态判定，每次保存都会扇出——编辑公告
正文、再次点「发布」都会给全员再推一次；而接收人变更必须继续生效（m2m 路径）。
"""

import pytest

from notifications.message import SiteMessageUtil
from notifications.models import MessageContent

pytestmark = pytest.mark.django_db

USER = MessageContent.NoticeChoices.USER
NOTICE = MessageContent.NoticeChoices.NOTICE


@pytest.fixture
def pushes(monkeypatch):
    """记录每次扇出：(notice_pk, 接收人 pk 集合)。"""
    pushed = []

    def _capture(notice, pks):
        pushed.append((notice.pk, {getattr(item, "pk", item) for item in pks}))
        return notice

    monkeypatch.setattr(SiteMessageUtil, "push_notice_messages", _capture)
    return pushed


class TestAnnouncementFanout:
    def test_create_published_announcement_fans_out(self, pushes, superuser, normal_user):
        notice = MessageContent.objects.create(title="公告", message="m", notice_type=NOTICE, publish=True)

        assert len(pushes) == 1
        assert pushes[0][0] == notice.pk
        assert pushes[0][1] == {superuser.pk, normal_user.pk}

    def test_edit_published_announcement_does_not_refan(self, pushes):
        notice = MessageContent.objects.create(title="公告", message="m", notice_type=NOTICE, publish=True)
        pushes.clear()

        notice.title = "公告（改标题）"
        notice.save()

        assert pushes == []

    def test_unpublish_does_not_fan_out(self, pushes):
        notice = MessageContent.objects.create(title="公告", message="m", notice_type=NOTICE, publish=True)
        pushes.clear()

        notice.publish = False
        notice.save()

        assert pushes == []

    def test_republish_transition_fans_out_once(self, pushes):
        notice = MessageContent.objects.create(title="公告", message="m", notice_type=NOTICE, publish=False)
        # 未发布的新建不扇出；再次保存（仍为未发布）同样不扇出
        assert pushes == []
        notice.save()
        assert pushes == []

        notice.publish = True
        notice.save()

        assert len(pushes) == 1
        # 已发布后再次保存（publish 未变化）不再重复推送
        notice.save()
        assert len(pushes) == 1


class TestUserNoticeFanout:
    def test_recipient_add_after_create_still_fans_out(self, pushes, normal_user):
        """m2m 路径保持原语义：新增接收人即推送（不受 created 判定影响）。"""
        notice = MessageContent.objects.create(title="私信", message="m", notice_type=USER, publish=True)
        assert pushes == []

        notice.notice_user.add(normal_user)
        assert len(pushes) == 1
        assert pushes[0][1] == {normal_user.pk}

    def test_edit_after_recipients_does_not_refan(self, pushes, normal_user):
        notice = MessageContent.objects.create(title="私信", message="m", notice_type=USER, publish=True)
        notice.notice_user.add(normal_user)
        pushes.clear()

        notice.message = "正文更新"
        notice.save()

        assert pushes == []

    def test_adding_second_recipient_fans_out_only_new_recipient(self, pushes, normal_user, superuser):
        notice = MessageContent.objects.create(title="私信", message="m", notice_type=USER, publish=True)
        notice.notice_user.add(normal_user)
        pushes.clear()

        notice.notice_user.add(superuser)

        # m2m post_add 只推送本次新增的接收人：首个接收人不应收到重复提醒
        assert len(pushes) == 1
        assert pushes[0][1] == {superuser.pk}

    def test_publish_transition_fans_out_existing_recipients(self, pushes, normal_user):
        notice = MessageContent.objects.create(title="私信", message="m", notice_type=USER, publish=False)
        notice.notice_user.add(normal_user)
        assert pushes == []

        notice.publish = True
        notice.save()

        assert len(pushes) == 1
        assert pushes[0][1] == {normal_user.pk}


def test_publish_transitioned_helper_semantics():
    """判定函数本身：新建恒真；更新仅在 False→True 时为真。"""
    from notifications.signal_handlers import PUBLISH_STATE_ATTR, notice_publish_transitioned

    class _Row:
        publish = True

    row = _Row()
    assert notice_publish_transitioned(row, created=True) is True

    setattr(row, PUBLISH_STATE_ATTR, True)
    assert notice_publish_transitioned(row, created=False) is False

    setattr(row, PUBLISH_STATE_ATTR, False)
    assert notice_publish_transitioned(row, created=False) is True

    row.publish = False
    assert notice_publish_transitioned(row, created=False) is False
