# -*- coding: utf-8 -*-
"""定时报表投递计划预览：下次投递时刻计算 + 计划快照 API。

口径：
1. next 口径是「严格未来」：恰好在命中分钟时给下一期（本期已发或被补跑）；
2. cron 优先于 frequency/send_time 三档；
3. 配置不可解析（非法 cron / send_time）时 valid=False 且不给下次时刻（fail-closed）。
"""

import datetime

import pytest
from django.utils import timezone

from dataset.models.dataset import Dataset, Report
from dataset.utils.report_schedule import next_due_at, schedule_snapshot

pytestmark = pytest.mark.django_db

REPORTS_URL = "/api/dataset/reports"

#: 固定基准时刻（避免依赖运行当天是星期几）
NOW = timezone.make_aware(datetime.datetime(2026, 12, 14, 10, 20))


@pytest.fixture
def dataset(superuser):
    return Dataset.objects.create(
        name="投递计划数据集",
        bound_model="identity.userinfo",
        visibility="shared",
        creator=superuser,
    )


def make_report(dataset, **kwargs):
    defaults = {
        "name": f"投递计划-{timezone.now().timestamp()}",
        "dataset": dataset,
        "recipients": ["plan@example.com"],
        "is_active": True,
    }
    defaults.update(kwargs)
    return Report.objects.create(**defaults)


class TestNextDueAt:
    def test_daily_after_send_time_rolls_to_tomorrow(self, dataset):
        report = make_report(dataset, frequency="daily", send_time="08:00")
        assert next_due_at(report, NOW) == NOW.replace(hour=8, minute=0, second=0) + datetime.timedelta(days=1)

    def test_daily_before_send_time_is_today(self, dataset):
        report = make_report(dataset, frequency="daily", send_time="23:00")
        assert next_due_at(report, NOW) == NOW.replace(hour=23, minute=0, second=0)

    def test_weekly_offsets_to_target_weekday(self, dataset):
        target_weekday = (NOW.weekday() + 2) % 7
        report = make_report(dataset, frequency="weekly", send_time="09:00", weekday=target_weekday)

        nxt = next_due_at(report, NOW)

        assert nxt.weekday() == target_weekday
        assert nxt == NOW.replace(hour=9, minute=0, second=0) + datetime.timedelta(days=2)

    def test_monthly_rolls_to_next_month(self, dataset):
        report = make_report(dataset, frequency="monthly", send_time="09:00", month_day=1)

        nxt = next_due_at(report, NOW)

        assert nxt.day == 1
        assert (nxt.year, nxt.month) == (2027, 1)

    def test_cron_takes_precedence(self, dataset):
        report = make_report(dataset, frequency="daily", send_time="08:00", cron_expression="0 9 * * *")

        nxt = next_due_at(report, NOW)

        assert nxt == NOW.replace(hour=9, minute=0, second=0) + datetime.timedelta(days=1)

    @pytest.mark.parametrize("bad", ["not a cron", "61 * * * *"])
    def test_invalid_cron_has_no_next_run(self, dataset, bad):
        report = make_report(dataset, cron_expression=bad)
        assert next_due_at(report, NOW) is None

    def test_invalid_send_time_has_no_next_run(self, dataset):
        report = make_report(dataset, send_time="25:00")
        assert next_due_at(report, NOW) is None


class TestScheduleSnapshot:
    def test_snapshot_reports_channels_and_counts(self, dataset):
        report = make_report(
            dataset,
            frequency="weekly",
            send_time="09:00",
            weekday=0,
            notify_channels=["email", "dingtalk"],
            im_recipients=["1", "2"],
        )

        data = schedule_snapshot(report, NOW)

        assert data["mode"] == "frequency"
        assert data["valid"] is True
        assert data["next_run_at"]
        assert data["channels"] == ["email", "dingtalk"]
        assert data["recipients_count"] == 1
        assert data["im_recipients_count"] == 2
        assert data["frequency"] == "weekly"

    def test_empty_channels_fall_back_to_email(self, dataset):
        report = make_report(dataset)
        assert schedule_snapshot(report, NOW)["channels"] == ["email"]


class TestSchedulePreviewApi:
    def test_returns_plan(self, auth_client, dataset):
        report = make_report(dataset, frequency="daily", send_time="08:00")

        body = auth_client.get(f"{REPORTS_URL}/{report.pk}/schedule-preview").json()

        assert body["code"] == 1000, body
        assert body["data"]["next_run_at"]
        assert body["data"]["valid"] is True
        assert body["data"]["is_active"] is True

    def test_invalid_cron_visible_as_not_valid(self, auth_client, dataset):
        report = make_report(dataset, cron_expression="not a cron")

        data = auth_client.get(f"{REPORTS_URL}/{report.pk}/schedule-preview").json()["data"]

        assert data["mode"] == "cron"
        assert data["valid"] is False
        assert data["next_run_at"] == ""
