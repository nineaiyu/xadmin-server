# -*- coding: utf-8 -*-
"""监控指标模块拆分后的边界守护（采集器 / 健康评分分文件，门面仍在 metrics）。

``ops_monitor.services.monitor.metrics`` 是 HTTP 视图与 WS 消费者共用的导入面：拆分后它必须
继续暴露同名函数对象（含阈值常量），否则监控两路会各自持有一份实现或口径漂移。
"""

from ops_monitor.services.monitor import metrics, metrics_collect, metrics_health

COLLECTORS = (
    "collect_live_metrics",
    "collect_services",
    "collect_redis_info",
    "collect_celery_status",
    "collect_slow_requests",
    "collect_task_health",
)
THRESHOLD_CONSTANTS = (
    "SLOW_REQUEST_WINDOW_HOURS",
    "SLOW_REQUEST_LIMIT",
    "TASK_HEALTH_WINDOW_DAYS",
    "TASK_HEALTH_RECENT_FAILURES",
    "TASK_HEALTH_TOP_TASKS",
    "TASK_HEALTH_MIN_SAMPLE",
)


class TestModuleBoundaries:
    def test_collectors_live_in_collect_module(self):
        for name in COLLECTORS:
            assert getattr(metrics_collect, name).__module__ == metrics_collect.__name__, name

    def test_health_summary_lives_in_health_module(self):
        assert metrics_health.collect_health_summary.__module__ == metrics_health.__name__

    def test_snapshot_stays_in_metrics(self):
        assert metrics.collect_latest_and_trend.__module__ == metrics.__name__


class TestImportPaths:
    def test_collectors_still_importable_from_metrics(self):
        for name in COLLECTORS:
            assert getattr(metrics, name) is getattr(metrics_collect, name), name

    def test_health_summary_still_importable_from_metrics(self):
        assert metrics.collect_health_summary is metrics_health.collect_health_summary

    def test_threshold_constants_still_importable_from_metrics(self):
        for name in THRESHOLD_CONSTANTS:
            assert getattr(metrics, name) == getattr(metrics_collect, name), name

    def test_consumers_resolve_through_metrics_facade(self):
        """视图与 WS 消费者只经 ``metrics`` 取函数，门面缺项会直接把它们打断。"""

        from ops_monitor import views as monitor_views
        from ops_monitor import ws as ws_monitor

        for module in (ws_monitor, monitor_views):
            assert module.metrics is metrics
