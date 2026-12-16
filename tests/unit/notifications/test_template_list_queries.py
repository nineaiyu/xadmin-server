# -*- coding: utf-8 -*-
"""消息模板列表的样例用户读取次数。

``list`` 会为每个注册的消息类型构造一条样例消息（模板默认值展示用），样例消息的
收件人由 ``get_test_user()`` 取「任一用户」——逐次查库会把同一条用户查询放大成
「消息类型数」条。收件人在一次请求内恒定，按请求复用即可；各应用自己的
``gen_test_msg`` 也必须走同一个取样入口（identity / approval 侧均已收口），
否则固定的几处直查仍会重复。
"""

import pytest
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from common.local import set_current_request

pytestmark = pytest.mark.django_db

LIST_URL = "/api/notifications/message-templates"


def _user_queries(ctx):
    return [q["sql"] for q in ctx.captured_queries if 'FROM "identity_userinfo"' in q["sql"]]


class TestTemplateListQueries:
    def test_sample_user_is_read_once_within_request(self, superuser):
        """同一请求内多次取样例收件人只查一次库。"""
        from notifications.notifications import UserMessage

        request = RequestFactory().get("/")
        set_current_request(request)
        try:
            with CaptureQueriesContext(connection) as ctx:
                first = UserMessage.get_test_user()
                second = UserMessage.get_test_user()
                third = UserMessage.get_test_user()
        finally:
            set_current_request(None)

        assert first is not None
        assert first.pk == second.pk == third.pk
        assert len(_user_queries(ctx)) == 1

    def test_list_does_not_repeat_sample_user_per_message_type(self, auth_client):
        from notifications.notifications import SYSTEM_MESSAGE_REGISTRY, USER_MESSAGE_REGISTRY

        # 守卫前提：注册表里有多个消息类型，才会暴露「逐类型各查一次」
        assert len(SYSTEM_MESSAGE_REGISTRY) + len(USER_MESSAGE_REGISTRY) >= 2

        assert auth_client.get(LIST_URL).status_code == 200
        with CaptureQueriesContext(connection) as ctx:
            resp = auth_client.get(LIST_URL)
        assert resp.status_code == 200, resp.data
        assert resp.data["data"], "列表应有消息类型行（否则查询计数会平凡通过）"

        queries = _user_queries(ctx)
        assert len(queries) == 1, f"样例用户被重复读取 {len(queries)} 次：{[sql[:80] for sql in queries]}"
