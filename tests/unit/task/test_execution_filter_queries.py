# -*- coding: utf-8 -*-
"""执行历史筛选元数据的查询数：定时任务候选标签不得逐行回查调度表达式。

``periodic_task`` 由 ``Meta.fields`` 自动生成 ModelChoiceFilter，choices 逐行取
``str(PeriodicTask)``；标签渲染会顺着 crontab / interval 外键各查一次，于是
search-fields 的 SQL 数随「周期任务行数 × 外键数」放大。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

pytestmark = pytest.mark.django_db

SEARCH_FIELDS_URL = "/api/task/executions/search-fields"
SCHEDULE_TABLES = ("django_celery_beat_crontabschedule", "django_celery_beat_intervalschedule")


@pytest.fixture
def periodic_tasks(db):
    """3 条 crontab 任务 + 3 条间隔任务（两类外键都要覆盖）。"""
    from django_celery_beat.models import CrontabSchedule, IntervalSchedule, PeriodicTask

    crontab = CrontabSchedule.objects.create(
        minute="*/5", hour="*", day_of_week="*", day_of_month="*", month_of_year="*"
    )
    interval = IntervalSchedule.objects.create(every=10, period=IntervalSchedule.MINUTES)
    for index in range(3):
        PeriodicTask.objects.create(name=f"周期任务{index}", task="demo.tasks.ping", crontab=crontab)
        PeriodicTask.objects.create(name=f"间隔任务{index}", task="demo.tasks.ping", interval=interval)


def _schedule_queries(ctx):
    return [q["sql"] for q in ctx.captured_queries if any(f'FROM "{table}"' in q["sql"] for table in SCHEDULE_TABLES)]


class TestExecutionSearchFieldsQueries:
    def test_schedule_labels_do_not_query_per_row(self, auth_client, periodic_tasks):
        # no_cache：每次都要走真实构建（载荷缓存 5 分钟，否则测不到构建期查询）
        assert auth_client.get(SEARCH_FIELDS_URL, {"no_cache": 1}).status_code == 200

        with CaptureQueriesContext(connection) as ctx:
            resp = auth_client.get(SEARCH_FIELDS_URL, {"no_cache": 1})
        assert resp.status_code == 200, resp.data

        # 守卫前提：候选确实下发（否则下面的查询计数会平凡通过）
        field = next(item for item in resp.data["data"] if item["key"] == "periodic_task")
        assert len(field["choices"]) >= 2

        queries = _schedule_queries(ctx)
        assert len(queries) <= 1, f"调度表达式被逐行回查 {len(queries)} 次：{[sql[:90] for sql in queries[:5]]}"
