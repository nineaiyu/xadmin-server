#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""进程内沙箱：并发闸门 + 超时 + 异常归一化 + 熔断（公共入口见 ``sandbox.py``）。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

from .sandbox_core import (
    _MISSING,
    CircuitBreaker,
    SandboxPolicy,
    SandboxResult,
    _ConcurrencyGate,
    _elapsed_ms,
    _failure_result,
    _record_stats,
    _Stats,
)

_MIN_POOL_WORKERS = 4


def _release_after_done(semaphore: threading.BoundedSemaphore) -> Callable[[Any], None]:
    """future 完成（含取消）回调：归还并发名额。"""

    def _callback(_done: Any) -> None:
        semaphore.release()

    return _callback


class InProcessSandbox:
    """进程内沙箱：并发闸门 + 超时 + 异常归一化 + 熔断。

    降级语义见 ``common.core.plugin.sandbox`` 模块 docstring。熔断参数取自构造时的
    默认策略（或注入的 ``breaker``）；单次调用的 ``policy`` 控制超时与并发上限
    （``mode`` 字段只用于路由，进程内沙箱始终就地执行）。
    """

    def __init__(
        self,
        policy: SandboxPolicy | None = None,
        *,
        breaker: CircuitBreaker | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._policy = policy or SandboxPolicy()
        self._breaker = breaker or CircuitBreaker(
            threshold=self._policy.circuit_breaker_threshold,
            reset_ms=self._policy.reset_ms,
            clock=clock,
        )
        self._stats = _Stats()
        self._gate = _ConcurrencyGate()
        self._lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._executor_workers = 0

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def _executor_for(self, workers: int) -> ThreadPoolExecutor:
        with self._lock:
            executor = self._executor
            if executor is not None and self._executor_workers >= workers:
                return executor
            if executor is not None:
                executor.shutdown(wait=False)
            size = max(workers, self._executor_workers, _MIN_POOL_WORKERS)
            executor = ThreadPoolExecutor(max_workers=size, thread_name_prefix="xadmin-sandbox")
            self._executor = executor
            self._executor_workers = size
            return executor

    def execute(
        self,
        fn: Callable[..., Any],
        *args: Any,
        policy: SandboxPolicy | None = None,
        key: str = "",
        fallback: Any = _MISSING,
        **kwargs: Any,
    ) -> SandboxResult:
        """在进程内沙箱执行 ``fn(*args, **kwargs)``（失败不抛，统一返回 :class:`SandboxResult`）。"""

        start = time.perf_counter()
        effective = policy or self._policy
        self._stats.incr(key, "executed")
        if not self._breaker.allow(key):
            return self._finish(
                key,
                _failure_result(
                    error=f"熔断器已打开：key={key!r}",
                    error_type="CircuitOpen",
                    elapsed_ms=_elapsed_ms(start),
                    runner="inprocess",
                    fallback=fallback,
                    circuit_open=True,
                ),
            )
        semaphore = self._gate.acquire(effective.max_concurrency)
        if semaphore is None:
            return self._finish(
                key,
                _failure_result(
                    error=f"并发已满：max_concurrency={effective.max_concurrency}",
                    error_type="ConcurrencyLimit",
                    elapsed_ms=_elapsed_ms(start),
                    runner="inprocess",
                    fallback=fallback,
                    busy=True,
                ),
                busy=True,
            )
        return self._finish(key, self._run(fn, args, kwargs, effective, key, start, fallback, semaphore))

    def _run(
        self,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        policy: SandboxPolicy,
        key: str,
        start: float,
        fallback: Any,
        semaphore: threading.BoundedSemaphore,
    ) -> SandboxResult:
        try:
            future = self._executor_for(policy.max_concurrency).submit(fn, *args, **kwargs)
        except RuntimeError as exc:
            semaphore.release()
            self._breaker.record_failure(key)
            return _failure_result(
                error=f"提交执行失败：{exc}",
                error_type=type(exc).__name__,
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
            )
        future.add_done_callback(_release_after_done(semaphore))
        try:
            value = future.result(timeout=policy.timeout_ms / 1000.0)
        except FuturesTimeoutError:
            future.cancel()
            self._breaker.record_failure(key)
            return _failure_result(
                error=f"执行超时：超过 {policy.timeout_ms} ms",
                error_type="TimeoutError",
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
                timed_out=True,
            )
        except Exception as exc:  # noqa: BLE001 沙箱边界：插件函数异常统一转为失败结果
            self._breaker.record_failure(key)
            return _failure_result(
                error=f"{type(exc).__name__}: {exc}",
                error_type=type(exc).__name__,
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
            )
        self._breaker.record_success(key)
        return SandboxResult(ok=True, value=value, elapsed_ms=_elapsed_ms(start), runner="inprocess")

    def _finish(self, key: str, result: SandboxResult, *, busy: bool = False) -> SandboxResult:
        _record_stats(self._stats, key, result, busy=busy)
        return result

    def stats(self, key: str | None = None) -> dict[str, int]:
        """执行统计快照（``key`` 为空返回聚合值）。"""

        return self._stats.snapshot(key)

    def reset(self, key: str | None = None) -> None:
        """清空统计与熔断状态（指定 ``key`` 只清该键）。"""

        self._stats.reset(key)
        self._breaker.reset(key)

    def shutdown(self, wait: bool = True) -> None:
        """关闭内部线程池（不留后台线程）。"""

        with self._lock:
            executor = self._executor
            self._executor = None
            self._executor_workers = 0
        if executor is not None:
            executor.shutdown(wait=wait)
