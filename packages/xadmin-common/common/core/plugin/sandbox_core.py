#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""沙箱公共原语：策略、结果、熔断器、统计与并发闸门。

被 ``sandbox_inprocess`` / ``sandbox_subprocess`` / ``sandbox``（门面与管理器）共同
使用；对外请从 ``common.core.plugin.sandbox`` 导入（稳定入口）。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .sandbox_gate import MAX_TRACKED_KEYS as MAX_TRACKED_KEYS
from .sandbox_gate import _ConcurrencyGate as _ConcurrencyGate
from .sandbox_gate import _GatePermit as _GatePermit
from .sandbox_gate import _GateSlot as _GateSlot

_MISSING: Any = object()
_SANDBOX_MODES = frozenset({"inprocess", "subprocess"})
_POSITIVE_FIELDS = ("timeout_ms", "max_concurrency", "circuit_breaker_threshold", "reset_ms")
_NON_NEGATIVE_FIELDS = ("memory_mb", "cpu_seconds")
#: 统计字段（``stats()`` 快照恒含全部键）
STAT_KEYS = ("executed", "succeeded", "failed", "timed_out", "circuit_open", "busy", "degraded")
#: 策略键归一：camelCase 与 snake_case 都接受
_POLICY_KEYS = {
    "mode": "mode",
    "timeoutms": "timeout_ms",
    "timeout_ms": "timeout_ms",
    "maxconcurrency": "max_concurrency",
    "max_concurrency": "max_concurrency",
    "circuitbreakerthreshold": "circuit_breaker_threshold",
    "circuit_breaker_threshold": "circuit_breaker_threshold",
    "resetms": "reset_ms",
    "reset_ms": "reset_ms",
    "memorymb": "memory_mb",
    "memory_mb": "memory_mb",
    "cpuseconds": "cpu_seconds",
    "cpu_seconds": "cpu_seconds",
}


class SandboxError(RuntimeError):
    """沙箱调用参数 / 协议错误（目标非法、payload 不可序列化等）。"""


@dataclass(frozen=True)
class SandboxPolicy:
    """沙箱策略：执行模式、超时、并发上限、熔断参数与资源限制（0 表示不设）。"""

    mode: str = "inprocess"
    timeout_ms: int = 5000
    max_concurrency: int = 4
    circuit_breaker_threshold: int = 5
    reset_ms: int = 30000
    memory_mb: int = 0
    cpu_seconds: int = 0

    def __post_init__(self) -> None:
        if self.mode not in _SANDBOX_MODES:
            raise ValueError(f"sandbox mode {self.mode!r} 不合法：仅支持 inprocess / subprocess")
        for name in _POSITIVE_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"sandbox {name} 必须是正整数，得到 {value!r}")
        for name in _NON_NEGATIVE_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"sandbox {name} 必须是非负整数，得到 {value!r}")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> SandboxPolicy:
        """由清单 / 配置映射构造策略（键接受 camelCase 与 snake_case，未知键报错）。"""

        if not isinstance(data, Mapping):
            raise ValueError(f"sandbox 策略必须是映射，得到 {type(data).__name__}")
        kwargs: dict[str, Any] = {}
        for raw_key, value in data.items():
            key = _POLICY_KEYS.get(str(raw_key).strip().lower())
            if key is None:
                raise ValueError(f"sandbox 策略包含未知字段：{raw_key!r}")
            kwargs[key] = value
        return cls(**kwargs)


@dataclass(frozen=True)
class SandboxResult:
    """沙箱执行结果（降级语义见 ``common.core.plugin.sandbox`` 模块 docstring）。"""

    ok: bool
    value: Any = None
    error: str = ""
    error_type: str = ""
    timed_out: bool = False
    degraded: bool = False
    circuit_open: bool = False
    elapsed_ms: float = 0.0
    runner: str = "inprocess"


@dataclass
class _CircuitEntry:
    state: str = "closed"
    failures: int = 0
    opened_at: float = 0.0
    probing: bool = False
    threshold: int = 0
    reset_seconds: float = 0.0


class CircuitBreaker:
    """按键记录连续失败的线程安全熔断器。

    状态机：``closed`` →（连续失败达到 ``threshold``）→ ``open`` →（经过 ``reset_ms``）
    → ``half_open``（只放行下一次试探，试探期间其余调用仍拒绝）→ 成功回 ``closed``，
    失败立即回 ``open`` 并重新计时。``clock`` 可注入（测试用假时钟），默认 ``time.monotonic``。
    """

    def __init__(
        self,
        threshold: int = 5,
        reset_ms: int = 30000,
        clock: Callable[[], float] | None = None,
        *,
        max_keys: int = MAX_TRACKED_KEYS,
    ) -> None:
        if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold <= 0:
            raise ValueError(f"circuit breaker threshold 必须是正整数，得到 {threshold!r}")
        if isinstance(reset_ms, bool) or not isinstance(reset_ms, int) or reset_ms <= 0:
            raise ValueError(f"circuit breaker reset_ms 必须是正整数，得到 {reset_ms!r}")
        if isinstance(max_keys, bool) or not isinstance(max_keys, int) or max_keys <= 0:
            raise ValueError(f"circuit breaker max_keys 必须是正整数，得到 {max_keys!r}")
        self._threshold = threshold
        self._reset_seconds = reset_ms / 1000.0
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.RLock()
        self._max_keys = max_keys
        self._entries: OrderedDict[str, _CircuitEntry] = OrderedDict()
        self._configs: OrderedDict[str, tuple[int, float]] = OrderedDict()

    def configure(self, key: str, *, threshold: int, reset_ms: int) -> None:
        """为单个键设定点级阈值 / 冷却（``execute(policy=...)`` 每次调用前注入）。

        未单独配置的键沿用构造时的默认值；同一键再次配置立即生效。键数超过
        ``max_keys`` 时淘汰最久未使用的配置与状态。
        """

        if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold <= 0:
            raise ValueError(f"circuit breaker threshold 必须是正整数，得到 {threshold!r}")
        if isinstance(reset_ms, bool) or not isinstance(reset_ms, int) or reset_ms <= 0:
            raise ValueError(f"circuit breaker reset_ms 必须是正整数，得到 {reset_ms!r}")
        reset_seconds = reset_ms / 1000.0
        with self._lock:
            if key in self._configs:
                self._configs.move_to_end(key)
            else:
                while len(self._configs) >= self._max_keys:
                    self._configs.popitem(last=False)
            self._configs[key] = (threshold, reset_seconds)
            entry = self._entries.get(key)
            if entry is not None:
                entry.threshold = threshold
                entry.reset_seconds = reset_seconds
                self._entries.move_to_end(key)

    def _entry(self, key: str) -> _CircuitEntry:
        entry = self._entries.get(key)
        if entry is None:
            while len(self._entries) >= self._max_keys:
                self._entries.popitem(last=False)
            threshold, reset_seconds = self._configs.get(key, (self._threshold, self._reset_seconds))
            entry = _CircuitEntry(threshold=threshold, reset_seconds=reset_seconds)
            self._entries[key] = entry
        else:
            self._entries.move_to_end(key)
        return entry

    def _refresh(self, entry: _CircuitEntry, now: float) -> None:
        reset_seconds = entry.reset_seconds or self._reset_seconds
        if entry.state == "open" and now - entry.opened_at >= reset_seconds:
            entry.state = "half_open"
            entry.probing = False

    def allow(self, key: str) -> bool:
        """该键当前是否放行一次执行（熔断打开拒绝；半开只放行一次试探）。"""

        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return True
            self._refresh(entry, self._clock())
            if entry.state == "closed":
                return True
            if entry.state == "open":
                return False
            if entry.probing:
                return False
            entry.probing = True
            return True

    def record_success(self, key: str) -> None:
        """记录一次成功：关闭熔断并清零连续失败计数。"""

        with self._lock:
            entry = self._entry(key)
            entry.state = "closed"
            entry.failures = 0
            entry.opened_at = 0.0
            entry.probing = False

    def record_failure(self, key: str) -> None:
        """记录一次失败：半开即重开；连续失败达阈值则打开熔断。"""

        with self._lock:
            entry = self._entry(key)
            entry.failures += 1
            entry.probing = False
            now = self._clock()
            if entry.state == "half_open":
                entry.state = "open"
                entry.opened_at = now
            elif entry.state == "closed" and entry.failures >= (entry.threshold or self._threshold):
                entry.state = "open"
                entry.opened_at = now

    def state(self, key: str) -> str:
        """该键当前熔断状态：``closed`` / ``open`` / ``half_open``（惰性推进冷却计时）。"""

        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return "closed"
            self._refresh(entry, self._clock())
            return entry.state

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """全部键的熔断状态快照（健康检查 / 诊断用）。"""

        with self._lock:
            now = self._clock()
            snapshot: dict[str, dict[str, Any]] = {}
            for key, entry in sorted(self._entries.items()):
                self._refresh(entry, now)
                snapshot[key] = {
                    "state": entry.state,
                    "failures": entry.failures,
                    "probing": entry.probing,
                    "opened_at": entry.opened_at,
                }
            return snapshot

    def reset(self, key: str | None = None) -> None:
        """清空熔断状态（指定 ``key`` 只清该键）。"""

        with self._lock:
            if key is None:
                self._entries.clear()
                self._configs.clear()
            else:
                self._entries.pop(key, None)
                self._configs.pop(key, None)

    def contains(self, key: str) -> bool:
        """该键是否存在熔断状态或配置（供管理器批量清理时一次判定精确 / 前缀语义）。"""

        with self._lock:
            return key in self._entries or key in self._configs

    def discard(self, key_or_prefix: str | None = None, *, prefix: bool | None = None) -> int:
        """清理熔断状态（``None`` 全清；``prefix`` 为 ``None`` 时精确键未命中按前缀匹配）。"""

        with self._lock:
            if key_or_prefix is None:
                removed = len(set(self._entries) | set(self._configs))
                self._entries.clear()
                self._configs.clear()
                return removed
            exact = key_or_prefix in self._entries or key_or_prefix in self._configs
            use_prefix = (not exact) if prefix is None else prefix
            keys = set(self._entries) | set(self._configs)
            targets = [key for key in keys if (key.startswith(key_or_prefix) if use_prefix else key == key_or_prefix)]
            for key in targets:
                self._entries.pop(key, None)
                self._configs.pop(key, None)
            return len(targets)


class _Stats:
    """线程安全的按 key 计数器（字段见 ``STAT_KEYS``；条目数有上界，超出按 LRU 淘汰）。"""

    def __init__(self, max_keys: int = MAX_TRACKED_KEYS) -> None:
        if isinstance(max_keys, bool) or not isinstance(max_keys, int) or max_keys <= 0:
            raise ValueError(f"stats max_keys 必须是正整数，得到 {max_keys!r}")
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, dict[str, int]] = OrderedDict()

    def incr(self, key: str, name: str) -> None:
        with self._lock:
            bucket = self._entries.get(key)
            if bucket is None:
                while len(self._entries) >= self._max_keys:
                    self._entries.popitem(last=False)
                bucket = dict.fromkeys(STAT_KEYS, 0)
                self._entries[key] = bucket
            else:
                self._entries.move_to_end(key)
            bucket[name] = bucket.get(name, 0) + 1

    def snapshot(self, key: str | None = None) -> dict[str, int]:
        with self._lock:
            totals = dict.fromkeys(STAT_KEYS, 0)
            keys = [key] if key is not None else list(self._entries)
            for item in keys:
                bucket = self._entries.get(item)
                if bucket is None:
                    continue
                for name, value in bucket.items():
                    totals[name] = totals.get(name, 0) + value
            return totals

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._entries.clear()
            else:
                self._entries.pop(key, None)

    def contains(self, key: str) -> bool:
        """该键是否存在统计条目。"""

        with self._lock:
            return key in self._entries

    def discard(self, key_or_prefix: str | None = None, *, prefix: bool | None = None) -> int:
        """清理统计条目（``None`` 全清；``prefix`` 为 ``None`` 时精确键未命中按前缀匹配）。"""

        with self._lock:
            if key_or_prefix is None:
                removed = len(self._entries)
                self._entries.clear()
                return removed
            exact = key_or_prefix in self._entries
            use_prefix = (not exact) if prefix is None else prefix
            targets = (
                [key for key in self._entries if key.startswith(key_or_prefix)]
                if use_prefix
                else [key for key in self._entries if key == key_or_prefix]
            )
            for key in targets:
                self._entries.pop(key, None)
            return len(targets)


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)


def _failure_result(
    *,
    error: str,
    error_type: str,
    elapsed_ms: float,
    runner: str,
    fallback: Any = _MISSING,
    timed_out: bool = False,
    circuit_open: bool = False,
    busy: bool = False,
) -> SandboxResult:
    """构造失败 / 降级结果（提供 fallback 时转为 ``ok=True, degraded=True``）。"""

    if fallback is not _MISSING:
        return SandboxResult(
            ok=True,
            value=fallback,
            error=error,
            error_type=error_type,
            timed_out=timed_out,
            degraded=True,
            circuit_open=circuit_open,
            elapsed_ms=elapsed_ms,
            runner=runner,
        )
    return SandboxResult(
        ok=False,
        error=error,
        error_type=error_type,
        timed_out=timed_out,
        degraded=busy or circuit_open,
        circuit_open=circuit_open,
        elapsed_ms=elapsed_ms,
        runner=runner,
    )


def _record_stats(stats: _Stats, key: str, result: SandboxResult, *, busy: bool = False) -> None:
    """记一次结果：正常成功记 ``succeeded``，其余记 ``failed``，并记原因与降级。"""

    normal = result.ok and not result.degraded
    stats.incr(key, "succeeded" if normal else "failed")
    if result.timed_out:
        stats.incr(key, "timed_out")
    if result.circuit_open:
        stats.incr(key, "circuit_open")
    if busy:
        stats.incr(key, "busy")
    if result.degraded:
        stats.incr(key, "degraded")
