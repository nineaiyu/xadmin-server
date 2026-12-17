# -*- coding: utf-8 -*-
"""运行时插件 watcher 可观测性统计 / 失败计数 / 抖动配置测试."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from devtools.services import plugin_runtime_watch
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import write_state
from devtools.services.plugin_runtime_watch import (
    DEFAULT_JITTER_RATIO,
    WATCH_JITTER_ENV,
    RuntimeWatcher,
    resolve_jitter_ratio,
)
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

PLUGIN_ID = "metrics_p"


def _wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _search_values(host: RuntimePluginHost, query: str = "q") -> list[str]:
    report = host.manager.extension_registry.call("core.search.provider", query)
    values: list[str] = []
    for batch in report.results:
        for item in batch:
            if isinstance(item, dict):
                values.append(str(item.get("value", "")))
    return values


class TestWatcherMetrics:
    def test_health_and_status_expose_watcher_stats_lifecycle(self, tmp_path: Path):
        plugin_dir = write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        try:
            initial = host.health()["watcher"]
            assert initial["interval"] is None
            assert initial["polls"] == 0 and initial["changes"] == 0 and initial["reloads"] == 0
            assert initial["syncs"] == 1 and initial["failures"] == 0
            assert initial["started_at"] is None and initial["last_poll_at"] is None
            assert initial["last_change_at"] is None and initial["last_error"] == ""
            assert initial["watcher_alive"] is False and initial["watcher_threads"] == 0
            assert host.status(PLUGIN_ID)["watcher"]["polls"] == 0

            assert host.start_watcher(interval=0.01, jitter_ratio=0.0) is True
            running = host.health()["watcher"]
            assert running["interval"] == 0.01
            assert running["jitter_ratio"] == 0.0
            assert running["started_at"]
            assert running["watcher_alive"] is True and running["watcher_threads"] == 1

            (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")
            assert _wait_until(lambda: _search_values(host) == ["v2:q"])
            assert _wait_until(
                lambda: (
                    host.health()["watcher"]["changes"] >= 1
                    and host.health()["watcher"]["reloads"] >= 1
                    and host.health()["watcher"]["polls"] >= 1
                    and host.health()["watcher"]["syncs"] >= 1
                )
            )
            stats = host.health()["watcher"]
            assert stats["last_poll_at"] and stats["last_change_at"]
            assert stats["failures"] == 0 and stats["last_error"] == ""
            assert host.status(PLUGIN_ID)["watcher"]["changes"] == stats["changes"]
        finally:
            assert host.stop_watcher() is True
        stopped = host.health()["watcher"]
        assert stopped["watcher_alive"] is False and stopped["watcher_threads"] == 0
        assert stopped["stopped_at"]

    def test_start_watcher_resets_stats_and_reset_keeps_interval(self, tmp_path: Path):
        write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        try:
            assert host.start_watcher(interval=0.01, jitter_ratio=0.0) is True
            assert _wait_until(lambda: host.health()["watcher"]["polls"] >= 2)
            assert host.reset_watch_stats() is None
            reset = host.health()["watcher"]
            assert reset["polls"] == 0 and reset["changes"] == 0 and reset["reloads"] == 0
            assert reset["syncs"] == 0 and reset["failures"] == 0 and reset["last_error"] == ""
            assert reset["last_poll_at"] is None and reset["last_change_at"] is None
            assert reset["interval"] == 0.01 and reset["jitter_ratio"] == 0.0
            assert reset["started_at"] and reset["watcher_alive"] is True
            assert host.stop_watcher() is True

            assert host.start_watcher(interval=0.5, jitter_ratio=0.0) is True
            fresh = host.health()["watcher"]
            assert fresh["polls"] == 0 and fresh["changes"] == 0 and fresh["reloads"] == 0
            assert fresh["syncs"] == 0 and fresh["failures"] == 0
            assert fresh["stopped_at"] is None and fresh["started_at"]
            assert fresh["interval"] == 0.5
        finally:
            host.stop_watcher()

    def test_watcher_poll_failures_and_last_error_are_recorded(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        host.scan_changes()

        def broken_snapshot(_root: Path) -> dict[str, Any]:
            raise PermissionError("simulated snapshot failure")

        try:
            assert host.start_watcher(interval=0.01, jitter_ratio=0.0) is True
            monkeypatch.setattr(plugin_runtime_watch, "snapshot_root", broken_snapshot)
            assert _wait_until(lambda: host.health()["watcher"]["failures"] >= 2)
            stats = host.health()["watcher"]
            assert stats["polls"] >= 2
            assert "PermissionError" in stats["last_error"]
            assert stats["watcher_alive"] is True
        finally:
            host.stop_watcher()
        assert host.health()["watcher"]["watcher_threads"] == 0

    def test_jitter_resolution_bounds_and_env_integration(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv(WATCH_JITTER_ENV, raising=False)
        assert resolve_jitter_ratio(None) == DEFAULT_JITTER_RATIO
        monkeypatch.setenv(WATCH_JITTER_ENV, "0")
        assert resolve_jitter_ratio(None) == 0.0
        monkeypatch.setenv(WATCH_JITTER_ENV, "not-a-number")
        assert resolve_jitter_ratio(None) == DEFAULT_JITTER_RATIO
        monkeypatch.setenv(WATCH_JITTER_ENV, "0.5")
        assert resolve_jitter_ratio(None) == 0.5
        assert resolve_jitter_ratio(0.0) == 0.0
        with pytest.raises(ValueError):
            resolve_jitter_ratio(1.5)
        with pytest.raises(ValueError):
            resolve_jitter_ratio(-0.1)

        def callback() -> None:
            return None

        with pytest.raises(ValueError):
            RuntimeWatcher(callback, interval=0)
        with pytest.raises(ValueError):
            RuntimeWatcher(callback, interval=0.01, jitter_ratio=1.5)

        watcher = RuntimeWatcher(callback, interval=0.01, jitter_ratio=0.5)
        delays = [watcher._next_delay() for _ in range(100)]
        assert all(0.005 <= delay <= 0.015 for delay in delays)
        assert len(set(delays)) > 1

        write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        host = RuntimePluginHost(tmp_path)
        monkeypatch.setenv(WATCH_JITTER_ENV, "0.2")
        try:
            assert host.start_watcher(interval=0.02) is True
            assert host.health()["watcher"]["jitter_ratio"] == 0.2
            assert host.stop_watcher() is True
            assert host.start_watcher(interval=0.02, jitter_ratio=0.0) is True
            assert host.health()["watcher"]["jitter_ratio"] == 0.0
        finally:
            host.stop_watcher()
