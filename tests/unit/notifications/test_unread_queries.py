"""未读弹窗（两档列表）的已读记录查询次数。

``unread`` 同时返回「通知（私信）」与「公告」两档各一页，两档由同一个
``UserNoticeSerializer`` 分别序列化。已读状态是逐页批量查一次的（查询数与消息
条数解耦），但每个序列化器实例按自己的页各查一次会让同一条查询重复发；两档的
页由视图一次算好已读映射后共享，故端点内该查询恒为 1 次。数值口径不变。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from notifications.models import MessageContent, MessageUserRead

pytestmark = pytest.mark.django_db

UNREAD_URL = "/api/notifications/site-messages/unread"


def _read_sql(ctx):
    """已读映射查询：直接取已读表的 (notice_id, unread) 投影（列表过滤语句不算）。"""
    return [q["sql"] for q in ctx.captured_queries if 'SELECT "notifications_messageuserread"."notice_id"' in q["sql"]]


@pytest.fixture
def unread_fixture(superuser):
    """两档各 2 条：私信 1 条已读 / 1 条未读；公告 1 条已读行 / 1 条无已读行。

    私信的已读行由接收人扇出自动补建（unread=True），这里把其中一条改成已读；
    公告族接收时不生成已读行，故直接建一条已读行模拟「已读」。
    """
    private = []
    for index in range(2):
        item = MessageContent.objects.create(
            title=f"private-{index}",
            message="m",
            notice_type=MessageContent.NoticeChoices.USER,
            publish=True,
        )
        item.notice_user.add(superuser)
        private.append(item)
    announcement = [
        MessageContent.objects.create(
            title=f"notice-{index}",
            message="m",
            notice_type=MessageContent.NoticeChoices.NOTICE,
            publish=True,
        )
        for index in range(2)
    ]
    MessageUserRead.objects.filter(owner=superuser, notice=private[0]).update(unread=False)
    MessageUserRead.objects.create(owner=superuser, notice=announcement[0], unread=False)
    return {"private": private, "announcement": announcement}


class TestUnreadQueries:
    def test_read_rows_fetched_once_for_both_lists(self, auth_client, unread_fixture):
        assert auth_client.get(UNREAD_URL).status_code == 200
        with CaptureQueriesContext(connection) as ctx:
            resp = auth_client.get(UNREAD_URL)

        assert resp.status_code == 200, resp.data
        assert len(_read_sql(ctx)) == 1, _read_sql(ctx)

    def test_unread_flags_match_stored_rows(self, auth_client, unread_fixture):
        """两档只回未读消息：已读消息被排除，未读消息的 unread 恒为真。

        第二档（公告）在共享已读映射下仍能正确判定，说明复用没有让另一档丢键。
        """
        resp = auth_client.get(UNREAD_URL)
        assert resp.status_code == 200, resp.data
        results = {item["key"]: item for item in resp.data["data"]["results"]}

        private_pks = {int(row["pk"]) for row in results["1"]["list"]}
        announcement_pks = {int(row["pk"]) for row in results["2"]["list"]}
        private, announcement = unread_fixture["private"], unread_fixture["announcement"]

        assert private[0].pk not in private_pks  # 已读
        assert private[1].pk in private_pks
        assert announcement[0].pk not in announcement_pks  # 有已读行 -> 已读
        assert announcement[1].pk in announcement_pks
        assert all(row["unread"] is True for row in results["1"]["list"] + results["2"]["list"])
