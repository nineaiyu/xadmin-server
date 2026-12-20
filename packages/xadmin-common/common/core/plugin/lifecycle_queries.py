#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时只读查询、依赖求解与审计回调登记（管理器 mixin）."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from common.core.package import PackageManifest
from common.core.plugin.dependencies import DependencyResolution, resolve_plugin_order
from common.core.plugin.lifecycle_models import PluginRecord, PluginStatus, copy_status
from common.core.plugin.lifecycle_observability import describe_plugin, health_snapshot

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_runtime import PluginRuntimeManager


class LifecycleQueryMixin:
    """``PluginRuntimeManager`` 的查询 / 审计登记能力（共享管理器锁与记录表）。"""

    _lock: Any
    _records: dict[str, PluginRecord]
    _audit_hooks: list[Callable[[dict[str, Any]], None]]

    def get(self, package_id: str) -> PluginStatus | None:
        with self._lock:
            record = self._records.get(package_id)
            return copy_status(record.status) if record is not None else None

    def list_plugins(self) -> list[PluginStatus]:
        with self._lock:
            return [copy_status(self._records[key].status) for key in sorted(self._records)]

    def status_map(self) -> dict[str, PluginStatus]:
        with self._lock:
            return {key: copy_status(self._records[key].status) for key in sorted(self._records)}

    def describe(self, package_id: str) -> dict[str, Any]:
        return describe_plugin(cast("PluginRuntimeManager", self), package_id)

    def health(self) -> dict[str, Any]:
        return health_snapshot(cast("PluginRuntimeManager", self))

    def resolve_order(
        self,
        manifests: Iterable[PackageManifest | Mapping[str, Any] | str | Path] | None = None,
        *,
        host_version: str = "",
        sdk_version: str = "",
    ) -> DependencyResolution:
        with self._lock:
            if manifests is None:
                sources: list[PackageManifest | Mapping[str, Any] | str | Path] = [
                    self._records[key].descriptor.manifest for key in sorted(self._records)
                ]
            else:
                sources = list(manifests)
        return resolve_plugin_order(sources, host_version=host_version, sdk_version=sdk_version)

    def register_lifecycle_audit_hook(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> Callable[[dict[str, Any]], None]:
        """登记生命周期转换审计回调（入参为转换载荷拷贝）。"""
        if not callable(callback):
            raise TypeError(f"lifecycle audit hook must be callable, got {type(callback).__name__}")
        with self._lock:
            if callback in self._audit_hooks:
                raise ValueError("生命周期审计回调已登记（重复登记 / lifecycle audit hook already registered）")
            self._audit_hooks.append(callback)
        return callback

    def unregister_lifecycle_audit_hook(self, callback: Callable[[dict[str, Any]], None]) -> bool:
        with self._lock:
            if callback in self._audit_hooks:
                self._audit_hooks.remove(callback)
                return True
        return False
