# -*- coding: utf-8 -*-
"""Prometheus 指标端点：令牌保护与显式关闭语义（默认值转正）。"""

import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db

URL = "/api/common/api/metrics"


@override_settings(METRICS_ENABLED=False)
def test_metrics_disabled_returns_404(api_client):
    """显式关闭：返回 404，不暴露端点存在性（默认已转开启）。"""
    assert api_client.get(URL).status_code == 404


@override_settings(METRICS_ENABLED=True, METRICS_TOKEN="")
def test_metrics_enabled_without_token_returns_403(api_client):
    """启用但未配置令牌：拒绝访问（否则等同于匿名暴露指标）。"""
    assert api_client.get(URL).status_code == 403


@override_settings(METRICS_ENABLED=True, METRICS_TOKEN="s3cret")
def test_metrics_enabled_requires_bearer_token(api_client):
    """启用且配置令牌：缺失/错误令牌 403，正确令牌 200 且返回指标文本。"""
    assert api_client.get(URL).status_code == 403
    assert api_client.get(URL, HTTP_AUTHORIZATION="Bearer wrong").status_code == 403

    response = api_client.get(URL, HTTP_AUTHORIZATION="Bearer s3cret")
    assert response.status_code == 200
    assert b"xadmin_http_requests_total" in response.content


@override_settings(METRICS_ENABLED=True, METRICS_TOKEN="s3cret")
def test_metrics_non_ascii_header_does_not_crash(api_client):
    """非 ASCII 令牌头：常量时间比较不得抛异常（403 而非 500）。"""
    response = api_client.get(URL, HTTP_AUTHORIZATION="Bearer 秘密")
    assert response.status_code == 403
    # 前缀命中但不是完整令牌同样拒绝
    assert api_client.get(URL, HTTP_AUTHORIZATION="Bearer s3cre").status_code == 403


def test_extra_collector_registration_and_exception_isolation(monkeypatch):
    from common import metrics

    original = list(metrics._METRICS_COLLECTORS)
    metrics.reset_metrics_collectors()
    try:
        baseline, _content_type = metrics.render_metrics()
        assert b"xadmin_test_collector" not in baseline

        def good_collector():
            return "# HELP xadmin_test_collector test\n# TYPE xadmin_test_collector gauge\nxadmin_test_collector 7\n"

        def broken_collector():
            raise RuntimeError("collector boom")

        metrics.register_metrics_collector(broken_collector)
        metrics.register_metrics_collector(good_collector)
        metrics.register_metrics_collector(good_collector)
        payload, _content_type = metrics.render_metrics()
        assert b"xadmin_test_collector 7" in payload
        assert payload.count(b"xadmin_test_collector 7") == 1
    finally:
        metrics.reset_metrics_collectors()
        metrics._METRICS_COLLECTORS[:] = original


@override_settings(METRICS_ENABLED=True, METRICS_TOKEN="s3cret")
def test_metrics_endpoint_includes_registered_plugin_metrics(api_client):
    from common import metrics
    from devtools.services.plugin_metrics import collect_plugin_metrics_prometheus

    original = list(metrics._METRICS_COLLECTORS)
    metrics.reset_metrics_collectors()
    try:
        response = api_client.get(URL, HTTP_AUTHORIZATION="Bearer s3cret")
        assert response.status_code == 200
        assert b"xadmin_plugin_" not in response.content

        metrics.register_metrics_collector(collect_plugin_metrics_prometheus)
        response = api_client.get(URL, HTTP_AUTHORIZATION="Bearer s3cret")
        assert response.status_code == 200
        assert b"xadmin_plugin_sandbox_executed_total" in response.content
        assert b"xadmin_plugin_info" in response.content
        assert b'instance="' in response.content
    finally:
        metrics.reset_metrics_collectors()
        metrics._METRICS_COLLECTORS[:] = original
