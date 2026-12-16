#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件文件轮询线程（后台 daemon 线程，Event 控制及时退出）.

只负责周期回调 ``callback()``；文件快照比较与 ``sync()`` / ``reload`` 由
:class:`devtools.services.plugin_runtime_host.RuntimePluginHost` 完成。
回调抛出的任何异常都在此隔离并记录日志，线程不会因此退出。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.utils import get_logger
from devtools.services.plugin_runtime_store import (
    diff_snapshots,
    safe_problem,
    snapshot_root,
)

if TYPE_CHECKING:
    from common.core.package import PackageManifest
    from common.core.plugin.lifecycle import PluginRuntimeManager

logger = get_logger(__name__)


class RuntimeWatcher:
    """后台 daemon 轮询线程：``Event.wait(interval)`` 驱动，``stop()`` 时 join 退出。"""

    def __init__(
        self,
        callback: Callable[[], Any],
        *,
        interval: float = 1.0,
        name: str = "xadmin-plugin-runtime-watcher",
    ) -> None:
        if interval <= 0:
            raise ValueError(f"watcher interval 必须为正数，得到 {interval!r}")
        self._callback = callback
        self._interval = float(interval)
        self._name = name
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    @property
    def interval(self) -> float:
        return self._interval

    def start(self) -> None:
        """启动后台线程（已启动时幂等）。"""

        if self._thread.is_alive():
            return
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                self._callback()
            except Exception:  # noqa: BLE001 后台轮询线程不得因单次异常退出
                logger.exception("运行时插件热重载轮询失败（已隔离）")

    def stop(self, timeout: float = 2.0) -> None:
        """通知退出并等待线程结束（当前线程调用时不 join 自己）。"""

        self._stop_event.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return self._thread.is_alive()


class RuntimeWatchMixin:
    """文件变化检测与轮询线程管理（宿主 mixin）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _manifests: dict[str, PackageManifest]
    _sync_problems: list[Any]
    _snapshot: dict[str, Any] | None
    _watcher: RuntimeWatcher | None

    if TYPE_CHECKING:

        def sync(self) -> dict[str, Any]: ...

        def _sync_payload_locked(self, removed: list[str]) -> dict[str, Any]: ...

    def _dir_to_id(self, dirname: str, manifests: dict[str, PackageManifest]) -> str:
        root = getattr(self, "_root", None)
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

        with self._lock:
            current = snapshot_root(self._root)
            if self._snapshot is None:
                self._snapshot = current
                return {
                    "changed": False,
                    "added": [],
                    "removed": [],
                    "modified": [],
                    "state_changed": False,
                    "changed_ids": [],
                }
            diff = diff_snapshots(self._snapshot, current)
            diff["changed_ids"] = self._map_dirs(diff["added"] + diff["modified"], self._manifests)
            return diff

    def reload_changed(self) -> dict[str, Any]:
        """检测变化并同步 / 热重载变更插件（新增按状态启用、删除从管理器移除）。"""

        with self._lock:
            current = snapshot_root(self._root)
            if self._snapshot is None:
                self._snapshot = current
                return self._changed_payload(False, [], [], [], {})
            diff = diff_snapshots(self._snapshot, current)
            self._snapshot = current
            if not diff["changed"]:
                return self._changed_payload(False, [], [], [], {})
            old_manifests = dict(self._manifests)
            removed_ids = self._map_dirs(diff["removed"], old_manifests)
            existing_before = set(self._manager.status_map())
            summary = self.sync()
            changed_ids = self._map_dirs(diff["added"] + diff["modified"], self._manifests)
            reloaded: list[str] = []
            for package_id in changed_ids:
                if package_id not in existing_before or self._manager.get(package_id) is None:
                    continue
                try:
                    self._manager.reload(package_id)
                    reloaded.append(package_id)
                except Exception as exc:  # noqa: BLE001 单个插件热重载失败隔离，继续其余插件
                    self._sync_problems.append(safe_problem(package_id, exc))
                    logger.warning("运行时插件热重载失败（已隔离）：package=%s error=%s", package_id, exc)
            return self._changed_payload(
                True,
                changed_ids,
                removed_ids,
                reloaded,
                {
                    "added": diff["added"],
                    "removed": diff["removed"],
                    "modified": diff["modified"],
                    "state_changed": diff["state_changed"],
                },
                removed=summary.get("removed", []),
            )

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

    def start_watcher(self, interval: float = 1.0) -> bool:
        """启动后台文件轮询线程（重复启动幂等；返回是否新启动）。"""

        with self._lock:
            if self._snapshot is None:
                self._snapshot = snapshot_root(self._root)
            if self._watcher is not None and self._watcher.is_alive():
                return False
            self._watcher = RuntimeWatcher(self.reload_changed, interval=interval)
            self._watcher.start()
            return True

    def stop_watcher(self, timeout: float = 2.0) -> bool:
        """停止后台轮询线程并 join（未运行时返回 ``False``）。"""

        with self._lock:
            watcher = self._watcher
            self._watcher = None
        if watcher is None:
            return False
        watcher.stop(timeout=timeout)
        return True

    def is_watching(self) -> bool:
        watcher = self._watcher
        return watcher is not None and watcher.is_alive()
