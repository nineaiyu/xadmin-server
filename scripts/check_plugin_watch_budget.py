#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件 watcher 事件驱动 / 轮询回退统计字段与性能预算门禁（不依赖真实 watchdog）.

快速模式（默认，确定性、不联网、不依赖 Django / 数据库）：

1. 注入 fake watchdog 模块验证 ``RuntimeWatcher`` 事件驱动路径：``driver == "watchdog"``、
   观察者完成 schedule / start / stop，事件唤醒后 ``watch_events`` 与 ``polls`` 递增，
   ``watch_stats`` 含完整字段且线程干净退出；
2. 阻断 watchdog 导入验证轮询回退路径：``driver == "polling"``、``watch_events == 0``、
   ``polls`` 递增且线程干净退出；
3. 若真实 watchdog 可用，仅做一次短事件唤醒探测并把结果作为信息输出（不因 CI 抖动判红）。

``--soak-seconds N`` 时追加短基准：在临时空目录启动 watcher（真实 watchdog 可用则用真实
driver，否则轮询），采集 ``driver`` / ``polls`` / ``watch_events`` / ``cpu_percent``，
并按宽松阈值给出 ``budget_ok``。

用法::

    python scripts/check_plugin_watch_budget.py [--json]
    python scripts/check_plugin_watch_budget.py --soak-seconds 2 --json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
import time
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
for _import_path in (
    str(REPO_ROOT),
    str(REPO_ROOT / "packages" / "xadmin-common"),
    str(REPO_ROOT / "packages" / "xadmin-devtools"),
):
    if _import_path not in sys.path:
        sys.path.insert(0, _import_path)

from devtools.services.plugin_runtime_watch import (  # noqa: E402
    RuntimeWatcher,
    RuntimeWatchMixin,
    new_watch_stats,
    watchdog_available,
    watcher_thread_count,
)

#: watch_stats 必须包含的统计字段
REQUIRED_STATS = (
    "interval",
    "jitter_ratio",
    "driver",
    "watch_events",
    "polls",
    "changes",
    "reloads",
    "syncs",
    "failures",
    "last_error",
    "started_at",
    "stopped_at",
    "last_poll_at",
    "last_change_at",
)
#: 浸泡基准的宽松 CPU 预算（%），仅用于避免 CI 抖动误报
SOAK_CPU_BUDGET_PERCENT = 20.0


class _FakeObserver:
    """最小 watchdog Observer 替身：记录 schedule / start / stop / join 调用。"""

    instances: list[_FakeObserver] = []

    def __init__(self) -> None:
        self.scheduled: list[tuple[Any, str, bool]] = []
        self.started = False
        self.stopped = False
        self.joined = False
        self.alive = False
        type(self).instances.append(self)

    def schedule(self, handler: Any, path: str, recursive: bool = False) -> None:
        self.scheduled.append((handler, path, recursive))

    def start(self) -> None:
        self.started = True
        self.alive = True

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float | None = None) -> None:
        self.joined = True
        self.alive = False

    def is_alive(self) -> bool:
        return self.alive


class _FakeEventHandler:
    """最小 watchdog FileSystemEventHandler 替身。"""

    def on_any_event(self, event: Any) -> None:
        return None


@contextmanager
def _fake_watchdog() -> Iterator[type[_FakeObserver]]:
    """向 sys.modules 注入 fake watchdog（退出时恢复原模块，不泄漏线程）。"""

    saved = {name: sys.modules.get(name) for name in ("watchdog", "watchdog.observers", "watchdog.events")}
    package = types.ModuleType("watchdog")
    observers = types.ModuleType("watchdog.observers")
    events = types.ModuleType("watchdog.events")
    observers.Observer = _FakeObserver  # type: ignore[attr-defined]
    events.FileSystemEventHandler = _FakeEventHandler  # type: ignore[attr-defined]
    package.observers = observers  # type: ignore[attr-defined]
    package.events = events  # type: ignore[attr-defined]
    sys.modules["watchdog"] = package
    sys.modules["watchdog.observers"] = observers
    sys.modules["watchdog.events"] = events
    _FakeObserver.instances = []
    try:
        yield _FakeObserver
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        _FakeObserver.instances = []


@contextmanager
def _block_watchdog() -> Iterator[None]:
    """阻断 watchdog 导入（模拟未安装可选依赖，强制回退轮询）。"""

    saved = {name: sys.modules.get(name) for name in ("watchdog.observers", "watchdog.events")}
    sys.modules["watchdog.observers"] = None  # type: ignore[assignment]
    sys.modules["watchdog.events"] = None  # type: ignore[assignment]
    try:
        yield
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


class _FakeManager:
    """最小管理器替身：空目录轮询不触发同步 / 重载路径。"""

    def status_map(self) -> dict[str, Any]:
        return {}


class _FakeHost(RuntimeWatchMixin):
    """最小 RuntimeWatchMixin 宿主：只走快照比较与统计记录，不加载插件。"""

    def __init__(self, root: Path) -> None:
        self._lock = threading.RLock()
        self._root = root
        self._manager = _FakeManager()
        self._manifests: dict[str, Any] = {}
        self._sync_problems: list[Any] = []
        self._snapshot: dict[str, Any] | None = None
        self._watcher: Any = None
        self._watch_stats: dict[str, Any] = new_watch_stats()
        self.state_backend = "file"
        self._applied_generation = 0

    def sync(self) -> dict[str, Any]:
        return {}

    def _sync_payload_locked(self, removed: list[str]) -> dict[str, Any]:
        return {"removed": list(removed)}

    def _dispatch_outbox_once(self) -> None:
        return None


def _wait_until(predicate: Any, timeout: float = 2.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _has_stats(stats: dict[str, Any]) -> bool:
    return all(key in stats for key in REQUIRED_STATS)


def _check_polling(root: Path) -> tuple[bool, dict[str, Any], dict[str, bool]]:
    """轮询回退路径：无 watchdog 时 driver=polling、watch_events=0、polls 递增。"""

    with _block_watchdog():
        host = _FakeHost(root)
        try:
            host.start_watcher(interval=0.01, jitter_ratio=0.0)
            initial = host.watch_stats()
            polled = _wait_until(lambda: host.watch_stats().get("polls", 0) >= 1)
            stats = host.watch_stats()
            checks = {
                "driver_polling": initial.get("driver") == "polling",
                "watch_events_zero": stats.get("watch_events") == 0,
                "polls_increment": polled and stats.get("polls", 0) >= 1,
                "stats_structure": _has_stats(stats),
                "watcher_alive": bool(stats.get("watcher_alive")),
            }
        finally:
            host.stop_watcher()
        stopped = host.watch_stats()
        checks["stopped_clean"] = not stopped.get("watcher_alive") and watcher_thread_count() == 0
        checks["stopped_driver"] = stopped.get("driver") == "polling"
        return all(checks.values()), stopped, checks


def _check_watchdog(root: Path) -> tuple[bool, dict[str, Any], dict[str, bool]]:
    """事件驱动路径（fake watchdog）：driver=watchdog、事件唤醒递增 watch_events / polls。"""

    with _fake_watchdog() as fake_observer:
        host = _FakeHost(root)
        try:
            host.start_watcher(interval=5.0, jitter_ratio=0.0)
            running = host.watch_stats()
            observer = fake_observer.instances[-1] if fake_observer.instances else None
            scheduled = bool(observer is not None and observer.started and len(observer.scheduled) == 1)
            handler = observer.scheduled[0][0] if scheduled and observer is not None else None
            if handler is not None:
                handler.on_any_event(object())
            woken = _wait_until(
                lambda: host.watch_stats().get("watch_events", 0) >= 1 and host.watch_stats().get("polls", 0) >= 1
            )
            stats = host.watch_stats()
            checks = {
                "driver_watchdog": running.get("driver") == "watchdog",
                "observer_scheduled": scheduled,
                "event_wakeup": woken and stats.get("watch_events", 0) >= 1,
                "polls_increment": stats.get("polls", 0) >= 1,
                "stats_structure": _has_stats(stats),
                "watcher_alive": bool(stats.get("watcher_alive")),
            }
        finally:
            host.stop_watcher()
        stopped = host.watch_stats()
        checks["stopped_clean"] = not stopped.get("watcher_alive") and watcher_thread_count() == 0
        checks["stopped_driver"] = stopped.get("driver") == "watchdog"
        checks["observer_stopped"] = bool(observer is not None and observer.stopped and observer.joined)
        return all(checks.values()), stopped, checks


def _real_watchdog_probe(root: Path) -> dict[str, Any]:
    """真实 watchdog 可用时做一次短事件唤醒探测（仅信息输出，不参与门禁判定）。"""

    if not watchdog_available():
        return {"available": False}
    fired = threading.Event()
    watcher = RuntimeWatcher(lambda: fired.set(), interval=5.0, root=root)
    started = time.monotonic()
    try:
        watcher.start()
        time.sleep(0.1)
        trigger_at = time.monotonic()
        (root / "probe.txt").write_text("probe", encoding="utf-8")
        woken = fired.wait(timeout=2.0)
        elapsed_ms = round((time.monotonic() - trigger_at) * 1000.0, 2) if woken else None
        return {
            "available": True,
            "driver": watcher.driver,
            "event_wakeup": woken,
            "event_wakeup_ms": elapsed_ms,
            "watch_events": watcher.watch_events,
            "startup_ms": round((trigger_at - started) * 1000.0, 2),
        }
    finally:
        watcher.stop()


def _run_soak(root: Path, seconds: float) -> dict[str, Any]:
    """短基准：真实 watchdog 可用用真实 driver，否则轮询；返回 driver / polls / cpu_percent。"""

    host = _FakeHost(root)
    cpu_start = time.process_time()
    wall_start = time.monotonic()
    try:
        host.start_watcher(interval=0.2, jitter_ratio=0.0)
        time.sleep(max(seconds, 0.05))
        stats = host.watch_stats()
    finally:
        host.stop_watcher()
    elapsed = max(time.monotonic() - wall_start, 0.001)
    cpu_percent = round((time.process_time() - cpu_start) / elapsed * 100.0, 3)
    return {
        "driver": stats.get("driver", ""),
        "polls": int(stats.get("polls", 0)),
        "watch_events": int(stats.get("watch_events", 0)),
        "cpu_percent": cpu_percent,
        "budget_percent": SOAK_CPU_BUDGET_PERCENT,
        "budget_ok": cpu_percent <= SOAK_CPU_BUDGET_PERCENT,
    }


def run_checks(soak_seconds: float = 0.0) -> dict[str, Any]:
    """执行全部检查并返回 JSON 友好摘要（不打印、不退出）。"""

    with tempfile.TemporaryDirectory(prefix="xadmin-watch-budget-") as tmp:
        root = Path(tmp)
        polling_ok, polling_stats, polling_checks = _check_polling(root)
        watchdog_ok, watchdog_stats, watchdog_checks = _check_watchdog(root)
        real_info = _real_watchdog_probe(root)
        soak: dict[str, Any] | None = None
        if soak_seconds > 0:
            soak = _run_soak(root, soak_seconds)
        checks = {"polling": polling_checks, "watchdog": watchdog_checks}
        ok = polling_ok and watchdog_ok
        if soak is not None:
            ok = ok and bool(soak["budget_ok"])
        summary: dict[str, Any] = {
            "ok": ok,
            "mode": "soak" if soak is not None else "fast",
            "driver": soak["driver"] if soak is not None else watchdog_stats.get("driver", ""),
            "polls": soak["polls"] if soak is not None else int(polling_stats.get("polls", 0)),
            "watch_events": int(watchdog_stats.get("watch_events", 0)),
            "cpu_percent": soak["cpu_percent"] if soak is not None else 0.0,
            "checks": checks,
            "real_watchdog": real_info,
        }
        if soak is not None:
            summary["soak"] = soak
        return summary


def _render_text(summary: dict[str, Any]) -> str:
    lines = [
        f"[watch-budget] 模式：{summary['mode']} · 结果：{'通过' if summary['ok'] else '失败'}",
        f"[watch-budget] driver={summary['driver']} polls={summary['polls']} "
        f"watch_events={summary['watch_events']} cpu_percent={summary['cpu_percent']}",
    ]
    for group, checks in summary["checks"].items():
        failed = [name for name, passed in checks.items() if not passed]
        lines.append(f"  - {group}: {'OK' if not failed else 'FAIL ' + ', '.join(failed)}")
    real = summary.get("real_watchdog") or {}
    if real.get("available"):
        lines.append(
            f"  - real watchdog: driver={real.get('driver')} event_wakeup={real.get('event_wakeup')} "
            f"watch_events={real.get('watch_events')}"
        )
    if "soak" in summary:
        soak = summary["soak"]
        lines.append(
            f"  - soak: cpu_percent={soak['cpu_percent']} budget_percent={soak['budget_percent']} "
            f"budget_ok={soak['budget_ok']}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行时插件 watcher 事件驱动 / 轮询回退统计字段与预算门禁")
    parser.add_argument("--json", action="store_true", help="输出 JSON 结构")
    parser.add_argument("--soak-seconds", type=float, default=0.0, help="附加短基准秒数（默认 0 = 快速模式）")
    args = parser.parse_args(argv)
    summary = run_checks(soak_seconds=max(args.soak_seconds, 0.0))
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(_render_text(summary))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
