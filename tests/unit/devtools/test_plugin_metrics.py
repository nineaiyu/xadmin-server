# -*- coding: utf-8 -*-
"""插件可观测性指标聚合与 Prometheus 渲染单测。"""

from __future__ import annotations

import re
from typing import Any

import pytest

from devtools.services import plugin_metrics
from devtools.services.plugin_metrics import (
    collect_plugin_metrics,
    escape_label_value,
    render_prometheus,
)

_SAMPLE_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*(?:\{[^}]*\})? -?(?:\d+(?:\.\d+)?|NaN|\+Inf|-Inf)$")


class _FakeSandboxManager:
    def __init__(self, snapshot: dict[str, Any] | None = None, *, fail: bool = False) -> None:
        self._snapshot = snapshot
        self._fail = fail

    def health_snapshot(self) -> dict[str, Any]:
        if self._fail:
            raise RuntimeError("sandbox snapshot failed")
        return self._snapshot or {}


class _FakeRuntimeHost:
    root = "/tmp/plugins_runtime"
    applied_generation = 3

    def __init__(self) -> None:
        self._watch = {
            "driver": "watchdog",
            "polls": 7,
            "watch_events": 2,
            "changes": 1,
            "reloads": 1,
            "syncs": 2,
            "failures": 0,
            "watcher_alive": True,
            "watcher_threads": 1,
            "interval": 1.0,
        }

    def watch_stats(self) -> dict[str, Any]:
        return dict(self._watch)

    def health(self) -> dict[str, Any]:
        return {
            "counts": {"total": 3, "available": 3, "enabled": 2, "errors": 1},
            "plugins": [
                {"id": "alpha", "state": "enabled"},
                {"id": "beta", "state": "enabled"},
                {"id": "gamma", "state": "failed"},
            ],
        }


def _full_metrics() -> dict[str, Any]:
    return {
        "generated_at": "2026-12-18T00:00:00.000+00:00",
        "version": '5.1.1"beta',
        "process_role": "web\\worker",
        "sandbox": {
            "available": True,
            "policy": {"mode": "inprocess", "timeout_ms": 5000},
            "inprocess": {
                "executed": 3,
                "succeeded": 2,
                "failed": 1,
                "timed_out": 0,
                "circuit_open": 1,
                "busy": 0,
                "degraded": 1,
            },
            "subprocess": {
                "executed": 1,
                "succeeded": 1,
                "failed": 0,
                "timed_out": 0,
                "circuit_open": 0,
                "busy": 0,
                "degraded": 0,
            },
            "circuits": {"closed": 1, "open": 1, "half_open": 0},
        },
        "runtime": {
            "available": True,
            "watching": True,
            "root": "/tmp/plugins_runtime",
            "generation": 3,
            "watch": {
                "driver": 'watchdog"quoted\\path\nline',
                "polls": 7,
                "watch_events": 2,
                "changes": 1,
                "reloads": 1,
                "syncs": 2,
                "failures": 0,
                "watcher_alive": True,
                "watcher_threads": 1,
                "interval": 1.0,
            },
        },
        "outbox": {
            "available": True,
            "enabled": True,
            "counts": {"pending": 2, "dead": 1, 'we"ird\n\\status': 4},
            "enqueue_failures": 4,
            "enqueue_last_error": "",
        },
        "plugins": {
            "available": True,
            "total": 3,
            "available_count": 3,
            "enabled": 2,
            "errors": 1,
            "by_state": {"enabled": 2, "failed": 1, 'we"ird\n\\state': 5},
        },
    }


class TestCollectPluginMetrics:
    def test_degrades_without_host_and_db(self, monkeypatch: pytest.MonkeyPatch):
        from devtools.services import event_outbox

        monkeypatch.setattr(event_outbox, "_get_outbox_model", lambda: None)

        metrics = collect_plugin_metrics(runtime_host=None, sandbox_manager=None)

        assert {"generated_at", "version", "process_role", "sandbox", "runtime", "outbox", "plugins"} <= set(metrics)
        assert metrics["version"]
        assert metrics["sandbox"]["available"] is False
        assert metrics["sandbox"]["inprocess"]["executed"] == 0
        assert metrics["sandbox"]["circuits"] == {"closed": 0, "open": 0, "half_open": 0}
        assert metrics["runtime"]["available"] is False
        assert metrics["runtime"]["watch"] == {}
        assert metrics["plugins"]["available"] is False
        assert metrics["plugins"]["total"] == 0
        assert metrics["outbox"]["available"] is False
        assert metrics["outbox"]["counts"] == {}
        # 无 DB 时仍返回合法 JSON 结构
        assert isinstance(metrics["outbox"]["enqueue_failures"], int)

    def test_outbox_enqueue_failures_preserved_when_model_unavailable(self, monkeypatch: pytest.MonkeyPatch):
        from devtools.services import event_outbox

        monkeypatch.setattr(event_outbox, "_get_outbox_model", lambda: None)
        monkeypatch.setattr(
            event_outbox,
            "outbox_enqueue_failure_stats",
            lambda: {"failures": 5, "last_error": "db down", "last_event_id": "e1"},
        )
        monkeypatch.setattr(event_outbox, "event_outbox_enabled", lambda: True)

        metrics = collect_plugin_metrics(runtime_host=None, sandbox_manager=None)

        outbox = metrics["outbox"]
        assert outbox["available"] is False
        assert outbox["enabled"] is True
        assert outbox["enqueue_failures"] == 5
        assert outbox["enqueue_last_error"] == "db down"

    def test_collect_aggregates_injected_sources(self):
        sandbox = _FakeSandboxManager(
            {
                "policy": {"mode": "inprocess", "timeout_ms": 5000},
                "circuits": {
                    "extension.core.search.provider": {"state": "open"},
                    "plugin_a": {"state": "closed"},
                },
                "inprocess": {
                    "executed": 3,
                    "succeeded": 2,
                    "failed": 1,
                    "timed_out": 0,
                    "circuit_open": 1,
                    "busy": 0,
                    "degraded": 1,
                },
                "subprocess": {
                    "executed": 1,
                    "succeeded": 1,
                    "failed": 0,
                    "timed_out": 0,
                    "circuit_open": 0,
                    "busy": 0,
                    "degraded": 0,
                },
            }
        )
        outbox = {
            "available": True,
            "enabled": True,
            "counts": {"pending": 2, "dead": 1},
            "enqueue_failures": 4,
            "enqueue_last_error": "",
        }

        metrics = collect_plugin_metrics(
            runtime_host=_FakeRuntimeHost(),
            sandbox_manager=sandbox,
            outbox_snapshot=outbox,
        )

        assert metrics["sandbox"]["available"] is True
        assert metrics["sandbox"]["policy"] == {"mode": "inprocess", "timeout_ms": 5000}
        assert metrics["sandbox"]["inprocess"]["executed"] == 3
        assert metrics["sandbox"]["subprocess"]["succeeded"] == 1
        assert metrics["sandbox"]["circuits"] == {"closed": 1, "open": 1, "half_open": 0}
        assert metrics["runtime"]["available"] is True
        assert metrics["runtime"]["watching"] is True
        assert metrics["runtime"]["root"] == "/tmp/plugins_runtime"
        assert metrics["runtime"]["generation"] == 3
        assert metrics["runtime"]["watch"]["driver"] == "watchdog"
        assert metrics["runtime"]["watch"]["polls"] == 7
        assert metrics["plugins"] == {
            "available": True,
            "total": 3,
            "available_count": 3,
            "enabled": 2,
            "errors": 1,
            "by_state": {"enabled": 2, "failed": 1},
        }
        assert metrics["outbox"] == outbox

    def test_sandbox_snapshot_failure_degrades(self):
        metrics = collect_plugin_metrics(
            runtime_host=None,
            sandbox_manager=_FakeSandboxManager(fail=True),
            outbox_snapshot={"available": False, "counts": {}},
        )
        assert metrics["sandbox"]["available"] is False
        assert metrics["sandbox"]["inprocess"]["executed"] == 0


class TestRenderPrometheus:
    def test_renders_sandbox_watch_outbox_plugins_and_escapes_labels(self):
        output = render_prometheus(_full_metrics())
        assert output.endswith("\n")
        lines = output.splitlines()
        assert all(line.startswith("#") or _SAMPLE_RE.match(line) for line in lines)
        joined = "\n".join(lines)

        assert "# HELP xadmin_plugin_sandbox_executed_total" in joined
        assert "# TYPE xadmin_plugin_sandbox_executed_total counter" in joined
        assert 'xadmin_plugin_sandbox_executed_total{executor="inprocess"} 3' in joined
        assert 'xadmin_plugin_sandbox_succeeded_total{executor="subprocess"} 1' in joined
        assert 'xadmin_plugin_sandbox_degraded_total{executor="inprocess"} 1' in joined
        assert 'xadmin_plugin_sandbox_circuits{state="open"} 1' in joined
        assert 'xadmin_plugin_sandbox_circuits{state="closed"} 1' in joined

        escaped_driver = escape_label_value('watchdog"quoted\\path\nline')
        assert escaped_driver == 'watchdog\\"quoted\\\\path\\nline'
        assert f'xadmin_plugin_watch_polls_total{{driver="{escaped_driver}"}} 7' in joined
        assert f'xadmin_plugin_watch_watch_events_total{{driver="{escaped_driver}"}} 2' in joined
        assert f'xadmin_plugin_watch_alive{{driver="{escaped_driver}"}} 1' in joined
        assert "xadmin_plugin_watch_threads" in joined

        weird_status = escape_label_value('we"ird\n\\status')
        weird_state = escape_label_value('we"ird\n\\state')
        assert 'xadmin_plugin_outbox_events{status="pending"} 2' in joined
        assert 'xadmin_plugin_outbox_events{status="dead"} 1' in joined
        assert 'xadmin_plugin_outbox_events{status="delivered"} 0' in joined
        assert f'xadmin_plugin_outbox_events{{status="{weird_status}"}} 4' in joined
        assert "xadmin_plugin_outbox_enqueue_failures_total 4" in joined

        assert 'xadmin_plugin_runtime_plugins{state="enabled"} 2' in joined
        assert 'xadmin_plugin_runtime_plugins{state="failed"} 1' in joined
        assert f'xadmin_plugin_runtime_plugins{{state="{weird_state}"}} 5' in joined
        assert "xadmin_plugin_runtime_plugins_total 3" in joined
        assert 'process_role="web\\\\worker"' in joined
        assert 'version="5.1.1\\"beta"' in joined

    def test_empty_metrics_still_valid_exposition(self):
        output = render_prometheus({})
        lines = output.splitlines()
        assert output.endswith("\n")
        assert any(line.startswith("# HELP xadmin_plugin_") for line in lines)
        assert any(line.startswith("# TYPE xadmin_plugin_") for line in lines)
        assert all(line.startswith("#") or _SAMPLE_RE.match(line) for line in lines)
        assert 'xadmin_plugin_sandbox_executed_total{executor="inprocess"} 0' in lines
        assert 'xadmin_plugin_watch_polls_total{driver="unknown"} 0' in lines
        assert 'xadmin_plugin_outbox_events{status="pending"} 0' in lines
        assert 'xadmin_plugin_runtime_plugins{state="enabled"} 0' in lines
        assert "xadmin_plugin_runtime_plugins_total 0" in lines
        assert 'xadmin_plugin_info{process_role="unknown",version="unknown"} 1' in lines

    def test_escape_label_value_handles_backslash_quote_newline(self):
        assert escape_label_value('a\\b"c\nd') == 'a\\\\b\\"c\\nd'
        assert escape_label_value(3) == "3"

    def test_render_none_collects_metrics(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(plugin_metrics, "collect_plugin_metrics", lambda: _full_metrics())
        output = render_prometheus(None)
        assert "xadmin_plugin_runtime_plugins_total 3" in output


def test_render_prometheus_labels_and_instance_collector(monkeypatch):
    from devtools.services import plugin_metrics

    text = render_prometheus(_full_metrics(), labels={"instance": "worker-1"})
    assert 'xadmin_plugin_sandbox_executed_total{executor="inprocess",instance="worker-1"} 3' in text
    assert 'xadmin_plugin_info{instance="worker-1"' in text
    assert 'xadmin_plugin_info{instance="worker-1",process_role="web\\\\worker"' in text
    assert render_prometheus(_full_metrics()) != text

    monkeypatch.setenv("XADMIN_INSTANCE", "worker-7")
    monkeypatch.setattr(plugin_metrics, "collect_plugin_metrics", _full_metrics)
    collected = plugin_metrics.collect_plugin_metrics_prometheus()
    assert 'instance="worker-7"' in collected
    assert "xadmin_plugin_sandbox_executed_total" in collected
