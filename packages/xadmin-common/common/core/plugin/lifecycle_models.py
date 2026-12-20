#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件生命周期数据模型：描述符与可序列化状态快照."""

from __future__ import annotations

import types
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from common.core.package import PackageManifest
from common.core.plugin.context import PluginContext, sandbox_policy_from_manifest
from common.core.plugin.lifecycle_errors import PluginState


@dataclass(frozen=True)
class PluginDescriptor:
    """已注册插件的不可变描述符（清单 + 根目录 + 入口模块覆盖 + 元数据）。"""

    package_id: str
    version: str
    path: Path
    manifest: PackageManifest
    module: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            object.__setattr__(self, "path", Path(self.path))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata or {})))


@dataclass
class PluginStatus:
    """插件运行时状态快照（``to_dict()`` 输出 JSON 友好结构）。"""

    package_id: str
    version: str
    state: PluginState = PluginState.DISCOVERED
    path: str = ""
    module_name: str = ""
    module_path: str = ""
    loaded_at: str = ""
    last_error: str = ""
    restart_count: int = 0
    mode: str = "inprocess"
    permissions: tuple[str, ...] = ()
    sandbox: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    callbacks: tuple[str, ...] = ()
    worker: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON 友好字典（状态为字符串、权限 / 回调为列表、沙箱 / 元数据 / worker 为拷贝）。"""
        return {
            "package_id": self.package_id,
            "version": self.version,
            "state": str(self.state),
            "path": self.path,
            "module_name": self.module_name,
            "module_path": self.module_path,
            "loaded_at": self.loaded_at,
            "last_error": self.last_error,
            "restart_count": self.restart_count,
            "mode": self.mode,
            "permissions": list(self.permissions),
            "sandbox": dict(self.sandbox),
            "metadata": dict(self.metadata),
            "callbacks": list(self.callbacks),
            "worker": dict(self.worker),
        }


@dataclass
class PluginRecord:
    """管理器内部记录：描述符 + 状态快照 + 运行中的上下文 / 模块 / 源码快照 / 持久 worker。"""

    descriptor: PluginDescriptor
    status: PluginStatus
    context: PluginContext | None = None
    module: types.ModuleType | None = None
    module_file: Path | None = None
    source_snapshot: Any | None = None
    snapshot_dir: Path | None = None
    worker: Any | None = None
    declared_extensions: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    declared_capabilities: dict[str, dict[str, Any]] = field(default_factory=dict)
    declared_events: dict[str, dict[str, Any]] = field(default_factory=dict)
    manager: Any | None = None


def copy_status(status: PluginStatus) -> PluginStatus:
    """复制状态快照（隔离外部修改）。"""
    return replace(
        status,
        sandbox=dict(status.sandbox),
        metadata=dict(status.metadata),
        worker=dict(status.worker),
    )


def apply_descriptor_status(status: PluginStatus, descriptor: PluginDescriptor) -> None:
    """把描述符的静态声明同步到状态对象（版本 / 路径 / 权限 / 沙箱 / 元数据）。"""
    manifest = descriptor.manifest
    policy = sandbox_policy_from_manifest(manifest)
    status.version = descriptor.version
    status.path = str(descriptor.path)
    status.mode = policy.mode
    status.permissions = tuple(getattr(manifest, "permissions", ()) or ())
    status.sandbox = asdict(policy)
    status.metadata = dict(descriptor.metadata)


def status_from_descriptor(descriptor: PluginDescriptor) -> PluginStatus:
    """由描述符构造初始 ``discovered`` 状态。"""
    status = PluginStatus(
        package_id=descriptor.package_id,
        version=descriptor.version,
        path=str(descriptor.path),
    )
    apply_descriptor_status(status, descriptor)
    return status
