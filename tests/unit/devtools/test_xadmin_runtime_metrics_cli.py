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
        assert result.payload["ok"] is True
        assert result.payload["format"] == "prometheus"
        assert result.payload["metrics"] == patched_collect
        assert result.payload["perspective"] == "current-cli-process"
        assert "当前 CLI 进程视角" in result.payload["note"]
        assert "GET /api/common/api/metrics" in result.payload["note"]
        text = "\n".join(result.lines)
        assert "# perspective: current-cli-process" in text
        assert "当前 CLI 进程视角" in text
        assert "GET /api/common/api/metrics" in text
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
        assert result.payload["perspective"] == "current-cli-process"
        parsed = json.loads("\n".join(result.lines))
        assert parsed["perspective"] == "current-cli-process"
        assert "GET /api/common/api/metrics" in parsed["note"]
        assert {key: value for key, value in parsed.items() if key not in {"perspective", "note"}} == patched_collect

    def test_json_output_flag_returns_payload_only(self, patched_collect: dict[str, Any]):
        result = run_runtime_metrics({"format": "json", "json_output": True})

        assert result.exit_code == 0
        assert result.lines == []
        assert result.payload["ok"] is True
        assert result.payload["format"] == "json"
        assert result.payload["metrics"] == patched_collect
        assert result.payload["perspective"] == "current-cli-process"
        assert "GET /api/common/api/metrics" in result.payload["note"]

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


class _RemoteMetricsResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getcode(self):
        return self.status

    def read(self):
        return self._body


_METRICS_TEXT = (
    "# HELP xadmin_plugin_watch_polls_total Watch polls\n"
    "# TYPE xadmin_plugin_watch_polls_total counter\n"
    'xadmin_plugin_watch_polls_total{driver="polling"} 7\n'
)


class TestRuntimeMetricsRemote:
    def test_url_prometheus_human_and_bearer(self, monkeypatch):
        import urllib.request

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return _RemoteMetricsResponse(_METRICS_TEXT.encode())

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_metrics({"url": "http://127.0.0.1:8896/", "token": "metrics-token"})

        assert result.exit_code == 0, result.payload
        request = captured["request"]
        assert request.full_url == "http://127.0.0.1:8896/api/common/api/metrics"
        assert request.get_header("Authorization") == "Bearer metrics-token"
        payload = result.payload
        assert payload["ok"] is True
        assert payload["format"] == "prometheus"
        assert payload["metrics"] == _METRICS_TEXT
        assert payload["metrics_text"] == _METRICS_TEXT
        assert payload["perspective"] == "server"
        assert payload["source_url"] == "http://127.0.0.1:8896"
        assert payload["endpoint"] == "/api/common/api/metrics"
        text = "\n".join(result.lines)
        assert "# perspective: server" in text
        assert "# source_url: http://127.0.0.1:8896" in text
        assert "# endpoint: /api/common/api/metrics" in text
        assert 'xadmin_plugin_watch_polls_total{driver="polling"} 7' in text

    def test_url_json_flag_returns_raw_text_and_env_fallback(self, monkeypatch):
        import urllib.request

        captured = {}
        monkeypatch.setenv("METRICS_TOKEN", "env-metrics")

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return _RemoteMetricsResponse(_METRICS_TEXT.encode())

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_metrics({"url": "http://127.0.0.1:8896", "format": "json", "json_output": True})

        assert result.exit_code == 0
        assert captured["request"].get_header("Authorization") == "Bearer env-metrics"
        payload = result.payload
        assert payload["format"] == "json"
        assert payload["metrics"] == _METRICS_TEXT
        assert payload["metrics_text"] == _METRICS_TEXT
        assert payload["perspective"] == "server"

    def test_url_403_returns_439_with_token_hint(self, monkeypatch):
        import io
        import urllib.error
        import urllib.request

        def fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                403,
                "Forbidden",
                hdrs=None,
                fp=io.BytesIO(b'{"detail":"Forbidden"}'),
            )

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_metrics({"url": "http://127.0.0.1:8896", "json_output": True})

        assert result.exit_code == 1
        assert result.payload["ok"] is False
        assert result.payload["perspective"] == "server"
        problem = result.payload["problems"][0]
        assert problem["code"] == "XADM-PKG-439"
        assert "HTTP 403" in problem["message"]
        assert "METRICS_TOKEN" in problem["message"]

    def test_url_connection_timeout_returns_439(self, monkeypatch):
        import urllib.error
        import urllib.request

        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError(TimeoutError("timed out"))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_metrics({"url": "http://127.0.0.1:1"})

        assert result.exit_code == 1
        problem = result.payload["problems"][0]
        assert problem["code"] == "XADM-PKG-439"
        assert "超时" in problem["message"]

    def test_url_invalid_scheme_returns_439_without_network(self, monkeypatch):
        import urllib.request

        called = {"count": 0}

        def fake_urlopen(request, timeout=None):
            called["count"] += 1
            return _RemoteMetricsResponse(b"")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_runtime_metrics({"url": "127.0.0.1:8896"})

        assert result.exit_code == 1
        assert called["count"] == 0
        assert result.payload["problems"][0]["code"] == "XADM-PKG-439"
        assert "http://" in result.payload["problems"][0]["message"]
