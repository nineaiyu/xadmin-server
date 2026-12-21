#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件生命周期运行时共享状态（显式契约）.

管理器与锁 / 查询 mixin 之间不再通过隐式私有属性互绑：共享可变状态集中在
:class:`LifecycleState` 中，由 :class:`LifecycleStateProvider` 协议声明；
:class:`LifecycleStateAccess` 仅保留既有端口 / 测试使用的访问器别名。
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_models import PluginRecord


@dataclass
class LifecycleState:
    """生命周期管理器的共享可变状态（锁 / 记录表 / 单插件锁 / 审计回调 / 最近转换）。"""

    lock: Any = field(default_factory=threading.RLock)
    plugin_locks: dict[str, Any] = field(default_factory=dict)
    records: dict[str, PluginRecord] = field(default_factory=dict)
    generation: Iterator[int] = field(default_factory=lambda: itertools.count(1))
    audit_hooks: list[Callable[[dict[str, Any]], None]] = field(default_factory=list)
    last_transition: dict[str, Any] | None = None


class LifecycleStateProvider(Protocol):
    """组合进管理器的协作者对共享状态的显式依赖契约。"""

    state: LifecycleState


class LifecycleStateAccess:
    """既有私有访问名到显式状态对象的桥接（端口与存量测试使用）。"""

    state: LifecycleState

    @property
    def _lock(self) -> Any:
        return self.state.lock

    @property
    def _records(self) -> dict[str, PluginRecord]:
        return self.state.records

    @property
    def _plugin_locks(self) -> dict[str, Any]:
        return self.state.plugin_locks

    @property
    def _audit_hooks(self) -> list[Callable[[dict[str, Any]], None]]:
        return self.state.audit_hooks

    @property
    def _last_transition(self) -> dict[str, Any] | None:
        return self.state.last_transition

    @_last_transition.setter
    def _last_transition(self, value: dict[str, Any] | None) -> None:
        self.state.last_transition = value
