#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件托管宿主的显式共享状态.

宿主各职责模块（发现 / 激活 / 查询 / 操作 / 归档 / 制品 / 完整性 / 轮询）通过
:class:`HostState` 读写同一份共享状态，不再各自声明并直读宿主的私有属性；
:class:`WatchState` 协议供轮询模块与独立脚本宿主复用同一状态面。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from common.core.package import PackageManifest, Problem
from devtools.services.plugin_runtime_store import new_watch_stats

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_runtime import PluginRuntimeManager


def _default_state_import() -> dict[str, Any]:
    return {
        "migrated": False,
        "state_imported": True,
        "enabled": [],
        "generation": None,
    }


@dataclass
class HostState:
    """运行时插件宿主的共享可变状态（跨职责模块显式共享）。"""

    root: Path
    state_backend: str
    manager: PluginRuntimeManager
    lock: Any = field(default_factory=threading.RLock)
    manifests: dict[str, PackageManifest] = field(default_factory=dict)
    manifest_errors: list[Problem] = field(default_factory=list)
    resolution_problems: list[Problem] = field(default_factory=list)
    sync_problems: list[Problem] = field(default_factory=list)
    order: tuple[str, ...] = ()
    activated_ids: set[str] = field(default_factory=set)
    activation_checked: dict[str, int] = field(default_factory=dict)
    activation_failures: dict[tuple[str, int], tuple[int, float]] = field(default_factory=dict)
    pending_activation_rollbacks: dict[tuple[str, int], int] = field(default_factory=dict)
    applied_permission_generations: dict[str, int] = field(default_factory=dict)
    applied_generation: int = 0
    applied_permission_generation: int = 0
    installation_tracking: bool | None = None
    control_readable: bool | None = None
    force_integrity_promote: set[str] = field(default_factory=set)
    snapshot: dict[str, Any] | None = None
    watcher: Any = None
    watch_stats: dict[str, Any] = field(default_factory=new_watch_stats)
    state_import: dict[str, Any] = field(default_factory=_default_state_import)
    artifact_sync_suspended: bool = False


class WatchState(Protocol):
    """轮询模块依赖的最小共享状态契约（完整宿主或兼容适配器均可满足）。"""

    lock: Any
    root: Path
    manager: Any
    manifests: dict[str, PackageManifest]
    sync_problems: list[Problem]
    snapshot: dict[str, Any] | None
    watcher: Any
    watch_stats: dict[str, Any]
    state_backend: str
    applied_generation: int
    applied_permission_generation: int
    control_readable: bool | None
