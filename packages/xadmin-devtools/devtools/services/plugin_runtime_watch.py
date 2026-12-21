#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件文件监听线程与运行统计（轮询 / 可选 watchdog 事件驱动，Event 控制及时退出）.

可导入 ``watchdog`` 且提供根目录时由文件系统事件唤醒（事件合并 + interval 上限兜底轮询），
缺失或初始化失败自动回退轮询；只负责回调 ``callback()``（支持可选间隔抖动避免多进程同刻集中扫描）；
文件快照比较与 ``sync()`` / ``reload`` 由 :class:`devtools.services.plugin_runtime_host.RuntimePluginHost` 完成。
控制面触发约定（见 `docs/adr/` 插件运行时框架文档 §六）：watcher 每轮比较控制面全局代次（启停 / 升级）与权限代次
（授权 / 撤权 / inprocess 撤销 / ``runtime reload`` 留下的按包重载标记），领先即 ``sync()`` 收敛；
文件后端的启用意图在状态文件里，只比较权限代次。回调抛出的任何异常都在此隔离并记录日志，
线程不会因此退出；宿主通过 ``watch_stats()`` 暴露 polls / changes / reloads / syncs / failures /
last_error / 时间戳 / 存活线程数等 JSON 友好统计（``start_watcher`` 清零、``reset_watch_stats`` 可显式重置）。
"""

from __future__ import annotations

import importlib
import random
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from common.core.package import PackageManifest
from common.utils import get_logger
from devtools.services.plugin_runtime_host_contract import RuntimeHostContract
from devtools.services.plugin_runtime_host_state import HostState, WatchState
from devtools.services.plugin_runtime_store import (
    BACKEND_DB,
    diff_snapshots,
    new_watch_stats,
    resolve_jitter_ratio,
    safe_problem,
    snapshot_root,
    status_signature,
    utc_now,
    watchdog_available,
)
from devtools.services.plugin_runtime_store import (
    DEFAULT_JITTER_RATIO as DEFAULT_JITTER_RATIO,
)
from devtools.services.plugin_runtime_store import (
    WATCH_JITTER_ENV as WATCH_JITTER_ENV,
)
from devtools.services.plugin_runtime_watch_state import LegacyWatchState

logger = get_logger(__name__)

#: watcher 线程名（测试与健康统计按此识别）
WATCHER_THREAD_NAME = "xadmin-plugin-runtime-watcher"


def watcher_thread_count() -> int:
    """当前进程存活的 watcher 线程数（按线程名识别）。"""

    return sum(1 for thread in threading.enumerate() if thread.name == WATCHER_THREAD_NAME and thread.is_alive())


class RuntimeWatcher:
    """后台 daemon 线程：可选 watchdog 事件驱动（事件合并 + 间隔上限兜底），否则轮询。"""

    def __init__(
        self,
        callback: Callable[[], Any],
        *,
        interval: float = 1.0,
        jitter_ratio: float = 0.0,
        name: str = WATCHER_THREAD_NAME,
        root: Path | None = None,
    ) -> None:
        if interval <= 0:
            raise ValueError(f"watcher interval 必须为正数，得到 {interval!r}")
        if jitter_ratio < 0 or jitter_ratio > 1:
            raise ValueError(f"jitter_ratio 必须在 0~1 之间，得到 {jitter_ratio!r}")
        self._callback = callback
        self._interval = float(interval)
        self._jitter_ratio = float(jitter_ratio)
        self._random = random.Random()
        self._name = name
        self._root = Path(root) if root is not None else None
        self._driver = "watchdog" if self._root is not None and watchdog_available() else "polling"
        self._stop_event = threading.Event()
        self._watch_event = threading.Event()
        self._watch_events = 0
        self._fallback_interval = min(max(self._interval, 0.05) * 5.0, 30.0)
        self._next_scan_at = 0.0
        self._last_tick_event = True
        self._observer: Any = None
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    @property
    def interval(self) -> float:
        return self._interval

    @property
    def fallback_interval(self) -> float:
        return self._fallback_interval

    @property
    def last_tick_event(self) -> bool:
        """最近一次唤醒回调是否由文件事件 / 兜底全量扫描触发（事件驱动空闲 tick 为 False）。"""

        return self._last_tick_event

    @property
    def jitter_ratio(self) -> float:
        return self._jitter_ratio

    @property
    def driver(self) -> str:
        return self._driver

    @property
    def watch_events(self) -> int:
        return self._watch_events

    def reset_watch_events(self) -> None:
        self._watch_events = 0

    def start(self) -> None:
        """启动后台线程（已启动时幂等；事件源不可用时回退轮询）。"""

        if self._thread.is_alive():
            return
        self._driver = "watchdog" if self._start_watchdog() else "polling"
        self._thread.start()

    def _next_delay(self) -> float:
        if self._jitter_ratio <= 0:
            return self._interval
        return self._interval * (1.0 + self._random.uniform(-self._jitter_ratio, self._jitter_ratio))

    def _build_handler(self, base: Any) -> Any:
        watcher = self

        class _Handler(base):
            def on_any_event(self, event: Any) -> None:
                # 观察者线程只置位事件，回调交给 watcher 线程执行
                watcher._watch_event.set()

        return _Handler()

    def _start_watchdog(self) -> bool:
        """尝试启动 watchdog 观察者；不可用或失败时告警并返回 False（走轮询）。"""

        if self._root is None or not watchdog_available():
            return False
        try:
            observers = importlib.import_module("watchdog.observers")
            events = importlib.import_module("watchdog.events")
            observer = observers.Observer()
            self._observer = observer
            observer.schedule(self._build_handler(events.FileSystemEventHandler), str(self._root), recursive=True)
            observer.start()
        except Exception as exc:  # noqa: BLE001 可选事件源失败必须回退轮询，不得抛出
            logger.warning("watchdog 初始化失败，回退轮询：%s", exc)
            self._stop_observer()
            return False
        return True

    def _stop_observer(self, timeout: float = 1.0) -> None:
        observer, self._observer = self._observer, None
        if observer is None:
            return
        try:
            observer.stop()
        except Exception:  # noqa: BLE001 观察者停止异常隔离
            logger.warning("停止 watchdog 观察者失败（已忽略）", exc_info=True)
        try:
            if observer.is_alive():
                observer.join(timeout=timeout)
        except Exception:  # noqa: BLE001 观察者 join 异常隔离
            logger.warning("等待 watchdog 观察者退出失败（已忽略）", exc_info=True)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            if self._driver == "watchdog":
                triggered = self._watch_event.wait(timeout=self._next_delay())
                if self._stop_event.is_set():
                    break
                now = time.monotonic()
                if triggered:
                    self._watch_event.clear()
                    self._watch_events += 1
                if triggered or now >= self._next_scan_at:
                    self._last_tick_event = True
                    self._next_scan_at = now + self._fallback_interval
                else:
                    self._last_tick_event = False
            elif self._stop_event.wait(self._next_delay()):
                break
            self._invoke_callback()

    def _invoke_callback(self) -> None:
        try:
            self._callback()
        except Exception:  # noqa: BLE001 后台轮询线程不得因单次异常退出
            logger.exception("运行时插件热重载轮询失败（已隔离）")

    def stop(self, timeout: float = 2.0) -> None:
        """通知退出并等待观察者与线程结束（当前线程调用时不 join 自己）。"""

        self._stop_event.set()
        self._watch_event.set()
        self._stop_observer(timeout=min(timeout, 1.0))
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return self._thread.is_alive()


class RuntimeWatchMixin(RuntimeHostContract):
    """文件变化检测与轮询线程管理（共享宿主显式状态与组合契约）。"""

    def _watch_state(self) -> WatchState:
        state = getattr(self, "state", None)
        return state if isinstance(state, HostState) else LegacyWatchState(self)

    # ------------------------------------------------------------ 运行统计

    def watch_stats(self) -> dict[str, Any]:
        """watcher 运行统计快照（含存活状态与线程数；线程安全、JSON 友好）。"""

        state = self._watch_state()
        with state.lock:
            data = dict(state.watch_stats)
            watcher = state.watcher
            if watcher is not None:
                data["driver"] = watcher.driver
                data["watch_events"] = watcher.watch_events
            data["watcher_alive"] = bool(watcher is not None and watcher.is_alive())
            data["watcher_threads"] = watcher_thread_count()
            return data

    def reset_watch_stats(self) -> None:
        """清零统计计数与时间戳；watcher 运行中时保留运行态并把 ``started_at`` 记为当前时刻。"""

        state = self._watch_state()
        with state.lock:
            watcher = state.watcher
            alive = watcher is not None and watcher.is_alive()
            stats = new_watch_stats()
            if alive and watcher is not None:
                stats["interval"] = watcher.interval
                stats["fallback_interval"] = watcher.fallback_interval
                stats["jitter_ratio"] = watcher.jitter_ratio
                stats["started_at"] = utc_now()
                stats["driver"] = watcher.driver
                watcher.reset_watch_events()
            state.watch_stats = stats

    def _record_watch_failure(self, message: str) -> None:
        state = self._watch_state()
        with state.lock:
            state.watch_stats["failures"] = int(state.watch_stats["failures"]) + 1
            state.watch_stats["last_error"] = message

    def _poll_once(self) -> None:
        """轮询线程单次回调：记录 polls / last_poll_at，异常计入 failures 后原样抛出。"""

        state = self._watch_state()
        with state.lock:
            state.watch_stats["polls"] = int(state.watch_stats["polls"]) + 1
            state.watch_stats["last_poll_at"] = utc_now()
        watcher = state.watcher
        idle_tick = watcher is not None and watcher.driver == "watchdog" and not watcher.last_tick_event
        if not idle_tick:
            try:
                self.reload_changed()
            except Exception as exc:  # noqa: BLE001 统计失败后原样抛出，由轮询线程隔离记录
                self._record_watch_failure(f"{type(exc).__name__}: {exc}")
                raise
        self._dispatch_outbox_once()

    def _dispatch_outbox_once(self) -> None:
        """顺带触发领域事件出箱自动分派（关闭或失败不影响插件轮询语义）。"""

        try:
            from devtools.services.event_outbox import maybe_dispatch_outbox

            maybe_dispatch_outbox(limit=20)
        except Exception:  # noqa: BLE001 出箱自动分派失败不得影响插件轮询
            logger.warning("领域事件出箱自动分派失败（已忽略）", exc_info=True)

    def _dir_to_id(self, dirname: str, manifests: dict[str, PackageManifest]) -> str:
        root = self._watch_state().root
        for manifest in manifests.values():
            manifest_root = Path(manifest.root).resolve()
            if root is not None:
                try:
                    parts = manifest_root.relative_to(Path(root).resolve()).parts
                except (OSError, ValueError):
                    parts = ()
                if parts and parts[0] == dirname:
                    return str(manifest.id)
            if manifest_root.name == dirname or str(manifest.id) == dirname:
                return str(manifest.id)
        return dirname

    def _map_dirs(self, dirnames: Sequence[str], manifests: dict[str, PackageManifest]) -> list[str]:
        mapped = [self._dir_to_id(name, manifests) for name in dirnames]
        return list(dict.fromkeys(mapped))

    def scan_changes(self) -> dict[str, Any]:
        """比较当前文件快照与上次基线；首次调用只建立基线（不触发重载）。"""

        state = self._watch_state()
        with state.lock:
            current = snapshot_root(state.root)
            if state.snapshot is None:
                state.snapshot = current
                return {
                    "changed": False,
                    "added": [],
                    "removed": [],
                    "modified": [],
                    "state_changed": False,
                    "changed_ids": [],
                }
            diff = diff_snapshots(state.snapshot, current)
            diff["changed_ids"] = self._map_dirs(diff["added"] + diff["modified"], state.manifests)
            return diff

    def _control_plane_readable_locked(self) -> bool:
        """控制面是否可读（DB 后端恒为真；文件后端探测一次并缓存，数据库不可达时不读控制面）."""

        state = self._watch_state()
        if state.state_backend == BACKEND_DB:
            return True
        if state.control_readable is None:
            from devtools.services.plugin_runtime_control import _db_unavailable_reason

            state.control_readable = not _db_unavailable_reason()
        return bool(state.control_readable)

    def _control_generations_locked(self) -> tuple[int, int] | None:
        """读取控制面 ``(全局代次, 权限代次)``；不可读 / 抖动时返回 ``None``（本轮按无变化处理）。"""

        if not self._control_plane_readable_locked():
            return None
        from devtools.services.plugin_runtime_control import db_control_generations

        try:
            return db_control_generations()
        except Exception as exc:  # noqa: BLE001 DB 抖动时本轮按无变化处理，下一轮再收敛
            self._record_watch_failure(f"generation: {exc}")
            return None

    def _generation_changed_locked(self) -> bool:
        """控制面代次是否领先于本进程已应用代次（DB 后端看全局 + 权限代次；文件后端只看权限代次）."""

        current = self._control_generations_locked()
        if current is None:
            return False
        generation, permission_generation = current
        state = self._watch_state()
        if state.state_backend == BACKEND_DB and generation != state.applied_generation:
            return True
        return permission_generation != state.applied_permission_generation

    def reload_changed(self) -> dict[str, Any]:
        """检测变化并同步 / 热重载变更插件（DB 后端按控制面全局代次与权限代次收敛，文件后端按权限代次）."""

        state = self._watch_state()
        with state.lock:
            current = snapshot_root(state.root)
            if state.snapshot is None:
                state.snapshot = current
                return self._changed_payload(False, [], [], [], {})
            diff = diff_snapshots(state.snapshot, current)
            generation_changed = self._generation_changed_locked()
            if not diff["changed"] and not generation_changed:
                state.snapshot = current
                return self._changed_payload(False, [], [], [], {})
            old_manifests = dict(state.manifests)
            removed_ids = self._map_dirs(diff["removed"], old_manifests)
            existing_before = set(state.manager.status_map())
            before_status: dict[str, tuple[str, str, str]] = {}
            for package_id in self._map_dirs(diff["added"] + diff["modified"], old_manifests):
                status = state.manager.get(package_id) if package_id in existing_before else None
                if status is not None:
                    before_status[package_id] = status_signature(status)
            summary = self.sync()
            state.snapshot = current
            changed_ids = self._map_dirs(diff["added"] + diff["modified"], state.manifests)
            sync_reloaded = set(summary.get("reloaded") or [])
            reloaded: list[str] = []
            for package_id in changed_ids:
                if package_id in sync_reloaded:
                    continue
                if package_id not in existing_before or state.manager.get(package_id) is None:
                    continue
                if before_status.get(package_id) != status_signature(state.manager.get(package_id)):
                    continue
                if self._reload_integrity_problems_locked(package_id):
                    continue
                try:
                    state.manager.reload(package_id)
                    reloaded.append(package_id)
                except Exception as exc:  # noqa: BLE001 单个插件热重载失败隔离，继续其余插件
                    state.sync_problems.append(safe_problem(package_id, exc))
                    self._record_watch_failure(f"reload {package_id}: {exc}")
                    logger.warning("运行时插件热重载失败（已隔离）：package=%s error=%s", package_id, str(exc))
            payload = self._changed_payload(
                True,
                changed_ids,
                removed_ids,
                reloaded,
                {
                    "added": diff["added"],
                    "removed": diff["removed"],
                    "modified": diff["modified"],
                    "state_changed": bool(diff["state_changed"] or generation_changed),
                },
                removed=summary.get("removed", []),
            )
            state.watch_stats["changes"] = int(state.watch_stats["changes"]) + 1
            state.watch_stats["last_change_at"] = utc_now()
            state.watch_stats["reloads"] = int(state.watch_stats["reloads"]) + len(reloaded)
            return payload

    def _changed_payload(
        self,
        changed: bool,
        changed_ids: list[str],
        removed_ids: list[str],
        reloaded: list[str],
        diff: dict[str, Any],
        *,
        removed: list[str] | None = None,
    ) -> dict[str, Any]:
        payload = self._sync_payload_locked(list(removed or []))
        payload.update(
            {
                "changed": changed,
                "changed_ids": changed_ids,
                "removed_ids": removed_ids,
                "reloaded": reloaded,
                "diff": diff,
            }
        )
        return payload

    def start_watcher(self, interval: float = 1.0, *, jitter_ratio: float | None = None) -> bool:
        """启动后台文件轮询线程（重复启动幂等；返回是否新启动）.

        每次新启动会清零运行统计；``jitter_ratio`` 缺省读环境变量
        ``XADMIN_PLUGIN_RUNTIME_WATCH_JITTER``（默认 ±10%，0 关闭）。
        """

        state = self._watch_state()
        with state.lock:
            if interval <= 0:
                raise ValueError(f"watcher interval 必须为正数，得到 {interval!r}")
            resolved_jitter = resolve_jitter_ratio(jitter_ratio)
            if state.snapshot is None:
                state.snapshot = snapshot_root(state.root)
            if state.watcher is not None and state.watcher.is_alive():
                return False
            watcher = RuntimeWatcher(self._poll_once, interval=interval, jitter_ratio=resolved_jitter, root=state.root)
            stats = new_watch_stats()
            stats["interval"] = float(interval)
            stats["fallback_interval"] = watcher.fallback_interval
            stats["jitter_ratio"] = resolved_jitter
            stats["started_at"] = utc_now()
            state.watch_stats = stats
            state.watcher = watcher
            watcher.start()
            stats["driver"] = watcher.driver
            return True

    def stop_watcher(self, timeout: float = 2.0) -> bool:
        """停止后台轮询线程并 join（未运行时返回 ``False``）。"""

        state = self._watch_state()
        with state.lock:
            watcher = state.watcher
            state.watcher = None
            if watcher is not None:
                state.watch_stats["stopped_at"] = utc_now()
                state.watch_stats["driver"] = watcher.driver
                state.watch_stats["watch_events"] = watcher.watch_events
        if watcher is None:
            return False
        watcher.stop(timeout=timeout)
        return True

    def is_watching(self) -> bool:
        watcher = self._watch_state().watcher
        return watcher is not None and watcher.is_alive()
