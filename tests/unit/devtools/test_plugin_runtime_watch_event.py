# -*- coding: utf-8 -*-
"""运行时插件 watcher 可选 watchdog 事件驱动 / 回退轮询测试."""

from __future__ import annotations

import sys
import threading
import time
import tomllib
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement

from devtools.services import plugin_runtime_watch
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_store import write_state
from devtools.services.plugin_runtime_watch import RuntimeWatcher, watchdog_available, watcher_thread_count
from tests.unit.devtools._plugin_runtime_helpers import (
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)

PLUGIN_ID = "event_p"


def _wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class _FakeObserver:
    """最小 watchdog Observer 替身：记录 schedule / start / stop / join 调用。"""

    instances: list[_FakeObserver] = []
    fail_schedule: bool = False

    def __init__(self) -> None:
        self.scheduled: list[tuple[Any, str, bool]] = []
        self.started = False
        self.stopped = False
        self.joined = False
        self.alive = False
        type(self).instances.append(self)

    def schedule(self, handler: Any, path: str, recursive: bool = False) -> None:
        if type(self).fail_schedule:
            raise OSError("simulated inotify limit")
        self.scheduled.append((handler, path, recursive))

    def start(self) -> None:
        self.started = True
        self.alive = True

    def stop(self) -> None:
        # 与真实 watchdog 一致：stop 只置停止信号，join 后线程才算退出
        self.stopped = True

    def join(self, timeout: float | None = None) -> None:
        self.joined = True
        self.alive = False

    def is_alive(self) -> bool:
        return self.alive


class _FakeEventHandler:
    """最小 watchdog FileSystemEventHandler 替身。"""

    def on_any_event(self, event: Any) -> None:
        raise AssertionError("基类事件方法不应被直接调用")


@pytest.fixture
def fake_watchdog(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_FakeObserver]]:
    """向 sys.modules 注入 fake watchdog（测试结束自动清理，不泄漏模块 / 线程）。"""

    package = types.ModuleType("watchdog")
    observers = types.ModuleType("watchdog.observers")
    events = types.ModuleType("watchdog.events")
    observers.Observer = _FakeObserver  # type: ignore[attr-defined]
    events.FileSystemEventHandler = _FakeEventHandler  # type: ignore[attr-defined]
    package.observers = observers  # type: ignore[attr-defined]
    package.events = events  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "watchdog", package)
    monkeypatch.setitem(sys.modules, "watchdog.observers", observers)
    monkeypatch.setitem(sys.modules, "watchdog.events", events)
    _FakeObserver.instances = []
    _FakeObserver.fail_schedule = False
    try:
        yield _FakeObserver
    finally:
        _FakeObserver.instances = []
        _FakeObserver.fail_schedule = False


@pytest.fixture
def no_watchdog(monkeypatch: pytest.MonkeyPatch) -> None:
    """阻断 watchdog 导入（模拟未安装可选依赖）。"""

    monkeypatch.setitem(sys.modules, "watchdog.observers", None)
    monkeypatch.setitem(sys.modules, "watchdog.events", None)


class TestWatchdogDetection:
    def test_watchdog_available_false_when_import_blocked(self, no_watchdog: None):
        assert watchdog_available() is False

    def test_watchdog_available_true_with_fake_modules(self, fake_watchdog: type[_FakeObserver]):
        assert watchdog_available() is True


class TestRuntimeWatcherDrivers:
    def test_polling_when_watchdog_unavailable(self, tmp_path: Path, no_watchdog: None):
        called = threading.Event()
        calls: list[int] = []

        def callback() -> None:
            calls.append(1)
            called.set()

        watcher = RuntimeWatcher(callback, interval=0.02, root=tmp_path)
        try:
            assert watcher.driver == "polling"
            assert watcher.watch_events == 0
            watcher.start()
            assert watcher.driver == "polling"
            assert called.wait(1.0) is True
            assert len(calls) >= 1
            assert watcher.is_alive() is True
        finally:
            watcher.stop()
        assert watcher.is_alive() is False
        assert watcher_thread_count() == 0

    def test_events_wake_watcher_faster_than_interval(self, tmp_path: Path, fake_watchdog: type[_FakeObserver]):
        called = threading.Event()
        calls: list[int] = []

        def callback() -> None:
            calls.append(1)
            called.set()

        watcher = RuntimeWatcher(callback, interval=5.0, root=tmp_path)
        try:
            watcher.start()
            assert watcher.driver == "watchdog"
            assert len(fake_watchdog.instances) == 1
            observer = fake_watchdog.instances[0]
            assert observer.started is True
            assert len(observer.scheduled) == 1
            handler, path, recursive = observer.scheduled[0]
            assert Path(path) == tmp_path
            assert recursive is True
            assert isinstance(handler, _FakeEventHandler)
            started_at = time.monotonic()
            handler.on_any_event(object())
            handler.on_any_event(object())
            assert called.wait(1.0) is True
            assert time.monotonic() - started_at < 1.0
            assert len(calls) >= 1
            assert _wait_until(lambda: watcher.watch_events >= 1, timeout=1.0)
        finally:
            watcher.stop()
        assert watcher.is_alive() is False
        assert observer.stopped is True
        assert observer.joined is True
        assert watcher_thread_count() == 0

    def test_watchdog_init_failure_falls_back_to_polling(self, tmp_path: Path, fake_watchdog: type[_FakeObserver]):
        fake_watchdog.fail_schedule = True
        called = threading.Event()

        def callback() -> None:
            called.set()

        watcher = RuntimeWatcher(callback, interval=0.02, root=tmp_path)
        try:
            watcher.start()
            assert watcher.driver == "polling"
            assert len(fake_watchdog.instances) == 1
            observer = fake_watchdog.instances[0]
            assert observer.started is False
            assert observer.stopped is True
            assert called.wait(1.0) is True
            assert watcher.watch_events == 0
            assert watcher.is_alive() is True
        finally:
            watcher.stop()
        assert watcher.is_alive() is False
        assert watcher_thread_count() == 0

    def test_start_is_idempotent_while_alive(self, tmp_path: Path, fake_watchdog: type[_FakeObserver]):
        watcher = RuntimeWatcher(lambda: None, interval=5.0, root=tmp_path)
        try:
            watcher.start()
            watcher.start()
            assert len(fake_watchdog.instances) == 1
            assert watcher.driver == "watchdog"
            assert watcher_thread_count() == 1
        finally:
            watcher.stop()
        assert watcher_thread_count() == 0


class TestMixinWatchStats:
    def test_start_watcher_exposes_driver_and_watch_events(self, tmp_path: Path, fake_watchdog: type[_FakeObserver]):
        write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        try:
            initial = host.watch_stats()
            assert initial["driver"] == ""
            assert initial["watch_events"] == 0

            assert host.start_watcher(interval=5.0, jitter_ratio=0.0) is True
            running = host.watch_stats()
            assert running["driver"] == "watchdog"
            assert running["watch_events"] == 0
            observer = fake_watchdog.instances[0]
            assert len(observer.scheduled) == 1
            assert Path(observer.scheduled[0][1]) == host.root

            handler = observer.scheduled[0][0]
            handler.on_any_event(object())
            assert _wait_until(lambda: host.watch_stats()["watch_events"] >= 1, timeout=1.0)
            assert host.watch_stats()["polls"] >= 1

            assert host.reset_watch_stats() is None
            reset = host.watch_stats()
            assert reset["driver"] == "watchdog"
            assert reset["watch_events"] == 0
            assert reset["watcher_alive"] is True
        finally:
            assert host.stop_watcher() is True
        stopped = host.watch_stats()
        assert stopped["driver"] == "watchdog"
        assert stopped["watcher_alive"] is False
        assert stopped["watcher_threads"] == 0
        assert observer.stopped is True and observer.joined is True

    def test_start_watcher_polls_without_watchdog(self, tmp_path: Path, no_watchdog: None):
        write_plugin(tmp_path, PLUGIN_ID, source=plugin_source("v1", search=True))
        write_state(tmp_path, [PLUGIN_ID])
        host = RuntimePluginHost(tmp_path)
        host.sync()
        try:
            assert host.start_watcher(interval=0.02, jitter_ratio=0.0) is True
            stats = host.watch_stats()
            assert stats["driver"] == "polling"
            assert stats["watch_events"] == 0
            assert _wait_until(lambda: host.watch_stats()["polls"] >= 1, timeout=1.0)
        finally:
            assert host.stop_watcher() is True
        assert host.watch_stats()["driver"] == "polling"
        assert host.watch_stats()["watcher_threads"] == 0

    def test_new_watch_stats_contains_new_fields(self):
        stats = plugin_runtime_watch.new_watch_stats()
        assert stats["driver"] == ""
        assert stats["watch_events"] == 0
        assert {"polls", "changes", "reloads", "syncs", "failures", "last_error"} <= set(stats)


def test_watchdog_declared_as_default_dependency():
    """watchdog 须在根运行依赖中声明 >=4：默认安装 / 容器构建 / 导出产物均可获得事件驱动。"""

    pyproject_path = Path(__file__).resolve().parents[3] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    requirements = [Requirement(spec) for spec in pyproject["project"]["dependencies"]]
    watchdog_specs = [req for req in requirements if req.name.lower() == "watchdog"]
    assert watchdog_specs, "根项目 [project].dependencies 未声明 watchdog"
    assert any(req.specifier.contains("4.0") and not req.specifier.contains("3.9") for req in watchdog_specs), (
        f"watchdog 声明需满足 >=4，实际：{[str(req.specifier) for req in watchdog_specs]}"
    )


@pytest.mark.skipif(not watchdog_available(), reason="未安装可选 watchdog 依赖，跳过真实事件驱动验证")
def test_real_watchdog_event_wakeup(tmp_path: Path):
    """真实 watchdog 依赖下：文件变更事件在远小于 interval 的时间内唤醒回调并干净停止。"""

    fired = threading.Event()
    hits: list[float] = []

    def callback() -> None:
        hits.append(time.monotonic())
        fired.set()

    watcher = RuntimeWatcher(callback, interval=10.0, root=tmp_path)
    watcher.start()
    try:
        assert watcher.driver == "watchdog"
        time.sleep(0.2)
        started = time.monotonic()
        (tmp_path / "change.txt").write_text("x", encoding="utf-8")
        assert fired.wait(timeout=3.0), "真实 watchdog 未在 3 秒内触发事件回调"
        assert time.monotonic() - started < 2.0
        assert len(hits) >= 1
    finally:
        watcher.stop()
    assert watcher.is_alive() is False
