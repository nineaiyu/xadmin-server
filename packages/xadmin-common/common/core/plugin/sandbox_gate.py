#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""沙箱并发闸门：按（桶, 上限）分桶的非阻塞并发控制与在途名额保护.

从 ``sandbox_core`` 拆出，保持执行状态原语的单一职责并满足文件行数门禁；对外仍由
``common.core.plugin.sandbox_core`` 再导出，兼容既有导入路径。
"""

from __future__ import annotations

import threading
from collections import OrderedDict

#: 执行状态（统计 / 熔断 / 并发桶）默认最大条目数，防长期插件 churn 无界增长
MAX_TRACKED_KEYS = 1024


class _GateSlot:
    """单个并发桶的槽位：信号量 + 当前在途名额计数（淘汰只看 ``active == 0`` 的空闲桶）。"""

    __slots__ = ("semaphore", "active")

    def __init__(self, limit: int) -> None:
        self.semaphore = threading.BoundedSemaphore(limit)
        self.active = 0


class _GatePermit:
    """已占用并发名额的一次性归还句柄：归还时同步递减桶的在途计数。"""

    __slots__ = ("_gate", "_slot", "_released", "_lock")

    def __init__(self, gate: _ConcurrencyGate, slot: _GateSlot) -> None:
        self._gate = gate
        self._slot = slot
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        with self._gate._lock:  # noqa: SLF001 归还名额与淘汰 / 清理共用闸门锁
            if self._slot.active > 0:
                self._slot.active -= 1
            try:
                self._slot.semaphore.release()
            except ValueError:  # pragma: no cover - 防御性：信号量已满时忽略
                pass


class _ConcurrencyGate:
    """按（桶, 上限）分桶的非阻塞并发闸门（超限即拒绝，不排队）。

    ``bucket`` 传调用点的键（扩展点 / 贡献 id / 插件 id）：不同点互不挤占并发额度，
    同一桶内按上限计数；不再按 ``limit`` 数值跨点共享信号量。桶数超过 ``max_buckets``
    时淘汰最久未使用的空闲桶（仍有在途名额的桶不淘汰，全忙且有新桶时拒绝，避免无界增长）。
    """

    def __init__(self, max_buckets: int = MAX_TRACKED_KEYS) -> None:
        if isinstance(max_buckets, bool) or not isinstance(max_buckets, int) or max_buckets <= 0:
            raise ValueError(f"concurrency gate max_buckets 必须是正整数，得到 {max_buckets!r}")
        self._max_buckets = max_buckets
        self._lock = threading.Lock()
        self._semaphores: OrderedDict[tuple[str, int], _GateSlot] = OrderedDict()

    def _evict_idle_locked(self) -> bool:
        for slot_key, slot in list(self._semaphores.items()):
            if slot.active > 0:
                continue
            self._semaphores.pop(slot_key, None)
            return True
        return False

    def acquire(self, limit: int, bucket: str = "") -> _GatePermit | None:
        """尝试获取 ``bucket`` 桶的一个名额；成功返回已占用的句柄（调用方负责 ``release``），否则 ``None``。"""

        with self._lock:
            slot_key = (bucket, limit)
            slot = self._semaphores.get(slot_key)
            if slot is None:
                while len(self._semaphores) >= self._max_buckets:
                    if not self._evict_idle_locked():
                        return None
                slot = _GateSlot(limit)
                self._semaphores[slot_key] = slot
            else:
                self._semaphores.move_to_end(slot_key)
            if not slot.semaphore.acquire(blocking=False):
                return None
            slot.active += 1
            return _GatePermit(self, slot)

    def contains(self, bucket: str) -> bool:
        """该桶是否存在并发槽位（精确匹配桶名）。"""

        with self._lock:
            return any(name == bucket for name, _limit in self._semaphores)

    def discard(self, bucket_or_prefix: str | None = None, *, prefix: bool | None = None) -> int:
        """清理并发桶（``None`` 全清；``prefix`` 为 ``None`` 时精确桶未命中按前缀匹配）。"""

        with self._lock:
            if bucket_or_prefix is None:
                removed = len(self._semaphores)
                self._semaphores.clear()
                return removed
            exact = any(bucket == bucket_or_prefix for bucket, _limit in self._semaphores)
            use_prefix = (not exact) if prefix is None else prefix
            targets = [
                slot
                for slot in self._semaphores
                if (slot[0].startswith(bucket_or_prefix) if use_prefix else slot[0] == bucket_or_prefix)
            ]
            for slot in targets:
                self._semaphores.pop(slot, None)
            return len(targets)
