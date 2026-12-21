#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时只读查询、依赖求解与审计回调登记（管理器 mixin）."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from common.core.package import PackageManifest
from common.core.plugin.dependencies import DependencyResolution, resolve_plugin_order
from common.core.plugin.lifecycle_models import PluginStatus, copy_status
from common.core.plugin.lifecycle_state import LifecycleStateProvider


class LifecycleQueryMixin(LifecycleStateProvider):
    """``PluginRuntimeManager`` 的查询 / 审计登记能力（共享管理器锁与记录表）。"""

    def get(self, package_id: str) -> PluginStatus | None:
        with self.state.lock:
            record = self.state.records.get(package_id)
            return copy_status(record.status) if record is not None else None

    def list_plugins(self) -> list[PluginStatus]:
        with self.state.lock:
            return [copy_status(self.state.records[key].status) for key in sorted(self.state.records)]

    def status_map(self) -> dict[str, PluginStatus]:
        with self.state.lock:
            return {key: copy_status(self.state.records[key].status) for key in sorted(self.state.records)}

    def resolve_order(
        self,
        manifests: Iterable[PackageManifest | Mapping[str, Any] | str | Path] | None = None,
        *,
        host_version: str = "",
        sdk_version: str = "",
    ) -> DependencyResolution:
        with self.state.lock:
            if manifests is None:
                sources: list[PackageManifest | Mapping[str, Any] | str | Path] = [
                    self.state.records[key].descriptor.manifest for key in sorted(self.state.records)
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
        with self.state.lock:
            if callback in self.state.audit_hooks:
                raise ValueError("生命周期审计回调已登记（重复登记 / lifecycle audit hook already registered）")
            self.state.audit_hooks.append(callback)
        return callback

    def unregister_lifecycle_audit_hook(self, callback: Callable[[dict[str, Any]], None]) -> bool:
        with self.state.lock:
            if callback in self.state.audit_hooks:
                self.state.audit_hooks.remove(callback)
                return True
        return False
