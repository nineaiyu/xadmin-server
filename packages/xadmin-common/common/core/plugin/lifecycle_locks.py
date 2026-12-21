#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时锁原语：全局短锁 + 单插件操作串行锁（管理器 mixin）.

锁层次约定：

- ``self._lock`` 只保护记录表、状态字段提交、最近转换与审计回调等短临界区，
  **绝不在持有它时执行插件回调或生命周期通知**；
- ``self._plugin_locks`` 为每个插件维护独立可重入锁，串行同一插件的
  ``load`` / ``enable`` / ``disable`` / ``unload`` / ``remove`` / ``reload`` / ``update``，
  不同插件之间互不阻塞；锁条目带引用计数，最后一个持有 / 等待者退出后即从
  ``self._plugin_locks`` 移除（长期插件 churn 不残留锁对象）；
- 获取顺序固定为「单插件锁 → 全局锁」，全局锁下不再获取单插件锁。
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from common.core.plugin.lifecycle_errors import PluginNotFoundError
from common.core.plugin.lifecycle_models import PluginRecord, PluginStatus, copy_status
from common.core.plugin.lifecycle_state import LifecycleStateProvider


class _PluginLockEntry:
    """单插件锁条目：可重入锁 + 当前持有 / 等待引用计数。"""

    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.refs = 0


class PluginLockMixin(LifecycleStateProvider):
    """全局短锁与单插件串行锁的公共访问方法。"""

    def _require(self, package_id: str) -> PluginRecord:
        record = self.state.records.get(package_id)
        if record is None:
            raise PluginNotFoundError(package_id)
        return record

    @contextmanager
    def _plugin_lock_scope(self, package_id: str) -> Iterator[Any]:
        """按 package_id 持有单插件锁；引用计数归零（无人持有 / 等待）时移除锁条目。"""
        with self.state.lock:
            entry = self.state.plugin_locks.get(package_id)
            if entry is None:
                entry = _PluginLockEntry()
                self.state.plugin_locks[package_id] = entry
            entry.refs += 1
            lock = entry.lock
        try:
            with lock:
                yield lock
        finally:
            with self.state.lock:
                entry.refs -= 1
                if entry.refs <= 0 and self.state.plugin_locks.get(package_id) is entry:
                    self.state.plugin_locks.pop(package_id, None)

    @contextmanager
    def _plugin_scope(self, package_id: str) -> Iterator[PluginRecord]:
        """短持全局锁取记录与单插件锁，释放全局锁后在单插件锁内执行操作。"""
        with self.state.lock:
            record = self._require(package_id)
        with self._plugin_lock_scope(package_id):
            with self.state.lock:
                if self.state.records.get(package_id) is not record:
                    raise PluginNotFoundError(package_id)
            yield record

    def _copy_status(self, record: PluginRecord) -> PluginStatus:
        """在全局锁下拷贝状态快照（与状态提交互斥）。"""
        with self.state.lock:
            return copy_status(record.status)

    def _commit_status(self, record: PluginRecord, **changes: Any) -> None:
        """短持全局锁提交状态字段，保证查询侧读到一致快照。"""
        with self.state.lock:
            for name, value in changes.items():
                setattr(record.status, name, value)
