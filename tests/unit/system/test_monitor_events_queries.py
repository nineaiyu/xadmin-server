# -*- coding: utf-8 -*-
"""监控事件查询的重复 SQL 收敛：告警计数三个指标合并为一条条件聚合。

``events`` 面板每次请求既取当页（含窗口内总数）又取角标计数（未恢复 / 24h 新增 /
24h 恢复）。改前三个角标指标各发一条 COUNT，「未恢复」与当页窗口的同表计数文本
还相同；合并为一条 ``Count(filter=...)`` 聚合后，同表计数只剩「角标聚合 + 当页总数」
两条，指标集合变化不再放大查询数。数值口径与改前一致。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from ops_monitor.models import MonitorAlert
from ops_monitor.views import MonitorViewSet

pytestmark = pytest.mark.django_db

ALERT_SQL = 'FROM "ops_monitor_monitoralert"'


def invoke_events(user):
    request = APIRequestFactory().get("/api/system/monitor/events?kind=alert&range=24h")
    force_authenticate(request, user=user)
    return MonitorViewSet.as_view({"get": "events"})(request)


def _alert_sql(ctx):
    return [q["sql"] for q in ctx.captured_queries if ALERT_SQL in q["sql"] and "count(" in q["sql"].lower()]


@pytest.fixture
def alerts():
    now = timezone.now()
    MonitorAlert.objects.create(item="disk_used", value=95, threshold=80, first_time=now, last_time=now)
    MonitorAlert.objects.create(
        item="cpu_percent",
        status=MonitorAlert.Status.RESOLVED,
        value=99,
        threshold=80,
        first_time=now,
        last_time=now,
        resolved_time=now,
    )


class TestAlertCountsQueries:
    def test_three_metrics_in_one_aggregate(self):
        """三个角标指标由一条条件聚合产出（当页总数另有一条，属必要查询）。"""
        from ops_monitor.services.monitor.events import alert_counts

        with CaptureQueriesContext(connection) as ctx:
            counts = alert_counts()

        assert len(_alert_sql(ctx)) == 1, _alert_sql(ctx)
        assert counts == {"firing": 0, "total_24h": 0, "resolved_24h": 0}

    def test_events_endpoint_counts_values_unchanged(self, superuser, alerts):
        assert invoke_events(superuser).data["data"]["total"] == 2  # 预热

        with CaptureQueriesContext(connection) as ctx:
            response = invoke_events(superuser)

        data = response.data["data"]
        assert data["total"] == 2
        assert data["counts"] == {"firing": 1, "total_24h": 2, "resolved_24h": 1}
        # 角标聚合 1 条 + 当页窗口总数 1 条
        assert len(_alert_sql(ctx)) == 2, _alert_sql(ctx)
        assert len([sql for sql in _alert_sql(ctx) if " filter (where" in sql.lower()]) == 1
