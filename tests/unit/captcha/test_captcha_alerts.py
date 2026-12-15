# -*- coding: utf-8 -*-
"""验证码风险告警：每窗口全局配额与超限汇总。"""

import uuid

import pytest
from django.core.cache import cache

from captcha import alerts


@pytest.fixture(autouse=True)
def _clean_budget(settings):
    settings.CAPTCHA_ALERT_ENABLED = True
    settings.CAPTCHA_ALERT_WINDOW_MINUTES = 10
    ttl = alerts._window()
    budget_key = f"{alerts.ALERT_BUDGET_PREFIX}_{ttl}"
    cache.delete(budget_key)
    yield
    cache.delete(budget_key)


@pytest.fixture
def published(monkeypatch):
    events = []

    class FakeMessage:
        def __init__(self, payload):
            self.payload = payload

        def publish_async(self):
            events.append(self.payload)

    monkeypatch.setattr("captcha.notifications.CaptchaRiskAlertMessage", FakeMessage)
    return events


def test_global_budget_merges_extra_alerts(settings, published):
    settings.CAPTCHA_ALERT_MAX_PER_WINDOW = 2
    prefix = uuid.uuid4().hex
    for index in range(5):
        alerts._send(f"ip_{prefix}_{index}", {"ip_hash": prefix})

    assert [event["kind"] for event in published] == [
        f"ip_{prefix}_0",
        f"ip_{prefix}_1",
        "suppressed",
    ]
    assert published[-1]["limit"] == 2
    assert published[-1]["window_minutes"] == 10


def test_zero_budget_means_unlimited(settings, published):
    settings.CAPTCHA_ALERT_MAX_PER_WINDOW = 0
    prefix = uuid.uuid4().hex
    for index in range(3):
        alerts._send(f"ip_{prefix}_{index}", {})
    assert len(published) == 3
