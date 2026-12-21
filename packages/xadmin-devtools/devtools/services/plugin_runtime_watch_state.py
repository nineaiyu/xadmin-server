#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""轮询模块的旧式宿主属性适配器.

``scripts/check_plugin_watch_budget.py`` 等独立脚本直接继承 ``RuntimeWatchMixin`` 并
设置旧式私有属性；本适配器把它们映射到显式 :class:`WatchState` 协议，避免轮询模块
继续依赖散落的私有属性契约。
"""

from __future__ import annotations

from typing import Any, cast

from common.core.package import PackageManifest, Problem


class LegacyWatchState:
    """把旧式宿主属性代理为 ``WatchState`` 字段（仅独立脚本 / 轻量替身使用）。"""

    __slots__ = ("_host",)

    def __init__(self, host: Any) -> None:
        self._host = host

    @property
    def lock(self) -> Any:
        return self._host._lock

    @lock.setter
    def lock(self, value: Any) -> None:
        self._host._lock = value

    @property
    def root(self) -> Any:
        return self._host._root

    @root.setter
    def root(self, value: Any) -> None:
        self._host._root = value

    @property
    def manager(self) -> Any:
        return self._host._manager

    @manager.setter
    def manager(self, value: Any) -> None:
        self._host._manager = value

    @property
    def manifests(self) -> dict[str, PackageManifest]:
        return cast(dict[str, PackageManifest], self._host._manifests)

    @manifests.setter
    def manifests(self, value: dict[str, PackageManifest]) -> None:
        self._host._manifests = value

    @property
    def sync_problems(self) -> list[Problem]:
        return cast(list[Problem], self._host._sync_problems)

    @sync_problems.setter
    def sync_problems(self, value: list[Problem]) -> None:
        self._host._sync_problems = value

    @property
    def snapshot(self) -> dict[str, Any] | None:
        return getattr(self._host, "_snapshot", None)

    @snapshot.setter
    def snapshot(self, value: dict[str, Any] | None) -> None:
        self._host._snapshot = value

    @property
    def watcher(self) -> Any:
        return getattr(self._host, "_watcher", None)

    @watcher.setter
    def watcher(self, value: Any) -> None:
        self._host._watcher = value

    @property
    def watch_stats(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._host._watch_stats)

    @watch_stats.setter
    def watch_stats(self, value: dict[str, Any]) -> None:
        self._host._watch_stats = value

    @property
    def state_backend(self) -> str:
        return str(self._host.state_backend)

    @state_backend.setter
    def state_backend(self, value: str) -> None:
        self._host.state_backend = value

    @property
    def applied_generation(self) -> int:
        return int(getattr(self._host, "_applied_generation", 0) or 0)

    @applied_generation.setter
    def applied_generation(self, value: int) -> None:
        self._host._applied_generation = value

    @property
    def applied_permission_generation(self) -> int:
        return int(getattr(self._host, "_applied_permission_generation", 0) or 0)

    @applied_permission_generation.setter
    def applied_permission_generation(self, value: int) -> None:
        self._host._applied_permission_generation = value

    @property
    def control_readable(self) -> bool | None:
        return getattr(self._host, "_control_readable", None)

    @control_readable.setter
    def control_readable(self, value: bool | None) -> None:
        self._host._control_readable = value
