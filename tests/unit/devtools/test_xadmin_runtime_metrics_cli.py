# -*- coding: utf-8 -*-
"""``xadmin runtime metrics`` 只读 CLI 动作单测（直接调用函数，无需 parser 接线）。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from devtools.services.xadmin_cli import runtime_metrics
from devtools.services.xadmin_cli.runtime_metrics import run_runtime_metrics

_SAMPLE_METRICS: dict[str, Any] = {
    "generated_at": "2026-12-18T00:00:00.000+00:00",
    "version": "5.1.1",
    "process_role": "cli",
    "sandbox": {
        "available": True,
        "policy": {"mode": "inprocess"},
        "inprocess": {
            "executed": 2,
            "succeeded": 2,
            "failed": 0,
            "timed_out": 0,
            "circuit_open": 0,
            "busy": 0,
            "degraded": 0,
        },
        "subprocess": {
            "executed": 0,
            "succeeded": 0,
            "failed": 0,
            "timed_out": 0,
            "circuit_open": 0,
            "busy": 0,
            "degraded": 0,
        },
        "circuits": {"closed": 0, "open": 0, "half_open": 0},
    },
    "runtime": {
        "available": True,
        "watching": True,
        "root": "/tmp/plugins_runtime",
        "generation": 1,
        "watch": {"driver": "polling", "polls": 5, "watch_events": 0, "watcher_alive": True},
    },
    "outbox": {"available": True, "enabled": True, "counts": {"pending": 1}, "enqueue_failures": 0},
    "plugins": {"available": True, "total": 1, "enabled": 1, "by_state": {"enabled": 1}},
}


@pytest.fixture
def patched_collect(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(runtime_metrics, "collect_plugin_metrics", lambda: _SAMPLE_METRICS)
    return _SAMPLE_METRICS


class TestRuntimeMetricsCli:
    def test_default_prometheus_text_output(self, patched_collect: dict[str, Any]):
        result = run_runtime_metrics({})

        assert result.exit_code == 0
        assert result.payload == {"ok": True, "format": "prometheus", "metrics": patched_collect}
        text = "\n".join(result.lines)
        assert "# HELP xadmin_plugin_sandbox_executed_total" in text
        assert "# TYPE xadmin_plugin_watch_polls_total counter" in text
        assert 'xadmin_plugin_watch_polls_total{driver="polling"} 5' in text
        assert 'xadmin_plugin_outbox_events{status="pending"} 1' in text
        assert 'xadmin_plugin_runtime_plugins{state="enabled"} 1' in text
        assert result.error_lines == []

    def test_format_json_outputs_single_json_document(self, patched_collect: dict[str, Any]):
        result = run_runtime_metrics({"format": "json"})

        assert result.exit_code == 0
        assert result.payload["format"] == "json"
        assert result.payload["metrics"] == patched_collect
        parsed = json.loads("\n".join(result.lines))
        assert parsed == patched_collect

    def test_json_output_flag_returns_payload_only(self, patched_collect: dict[str, Any]):
        result = run_runtime_metrics({"format": "json", "json_output": True})

        assert result.exit_code == 0
        assert result.lines == []
        assert result.payload == {"ok": True, "format": "json", "metrics": patched_collect}

    def test_unsupported_format_returns_exit_code_2(self, patched_collect: dict[str, Any]):
        result = run_runtime_metrics({"format": "xml"})

        assert result.exit_code == 2
        assert result.payload["ok"] is False
        assert result.payload["problems"][0]["code"] == "XADM-PKG-102"
        assert any("xml" in line for line in result.error_lines)
        assert result.lines == []

    def test_format_is_case_insensitive(self, patched_collect: dict[str, Any]):
        result = run_runtime_metrics({"format": "JSON", "json_output": True})
        assert result.exit_code == 0
        assert result.payload["format"] == "json"
