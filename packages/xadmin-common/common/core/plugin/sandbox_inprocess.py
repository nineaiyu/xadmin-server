#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""进程内沙箱：并发闸门 + 超时 + 异常归一化 + 熔断（公共入口见 ``sandbox.py``）。

后台执行使用内部管理的 **有界 daemon 工作线程池**：超时后调用线程立即返回，**并发名额
当场归还**（不会泄漏），但 Python 线程无法被强杀，目标任务仍会在后台继续运行直至自然
结束；daemon 线程不会阻塞解释器退出。工作线程数按并发上限懒扩容并保持有界（硬上限
``2 × max_concurrency`` 且不超过池总上限 64）：超时泄漏占满工作线程时补位一个线程，
避免额度回收后仍无线程可用。插件抛出的任意异常（含 ``SystemExit`` / ``KeyboardInterrupt``
等 ``BaseException``）都归一化为失败结果，不穿透调用方。
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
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


class _PoolSaturatedError(RuntimeError):
    """工作线程池已满：没有空闲线程且无法继续扩容（立即拒绝，不进入排队等超时）."""


class _Task:
    """一次后台执行的完成槽：结果 / 异常、完成事件与取消标记。"""

    __slots__ = ("done", "value", "error", "cancelled")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class _Slot:
    """一次性归还的并发名额：超时返回与后台任务结束可能竞争，保证只 ``release`` 一次。"""

    __slots__ = ("_lock", "_released", "_semaphore")

    def __init__(self, semaphore: Any) -> None:
        self._semaphore = semaphore
        self._lock = threading.Lock()
        self._released = False

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._semaphore.release()


class _DaemonWorkerPool:
    """有界 daemon 工作线程池：按并发上限懒扩容，空闲轮询退出，关闭后可重启。

    不使用 ``ThreadPoolExecutor``：其工作线程为非 daemon，解释器退出时会等待仍在运行的任务
    （例如超时后仍未结束的插件调用）从而卡住进程。
    """

    _IDLE_POLL_SECONDS = 0.05
    #: 工作线程总数硬上限（防超大 max_concurrency 或超时泄漏造成线程无限增长）
    MAX_WORKERS = 64

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._target = 0
        self._busy = 0
        self._cap = 0
        self._stopping = False

    def submit(self, job: Callable[[], None], *, workers: int) -> None:
        """提交任务；必要时把工作线程扩容到 ``workers``，池满时立即拒绝（``_PoolSaturatedError``）.

        超时任务仍占着工作线程：当线程全忙而并发名额已被回收时，在 ``2 × workers`` 的
        硬上限内补一个线程；达到硬上限仍无线程可用时立即抛 ``_PoolSaturatedError``，
        不再把任务排进队列等待超时后才延迟执行。
        """
        with self._lock:
            self._stopping = False
            self._grow(workers)
            self._cap = min(max(self._cap, workers * 2), self.MAX_WORKERS)
            if self._busy >= self._target and self._target < self._cap:
                self._grow(self._target + 1)
            if self._busy >= self._target:
                raise _PoolSaturatedError(f"工作线程池已满（workers={self._target}，上限={self.MAX_WORKERS}）")
            self._queue.put(job)

    def _grow(self, count: int) -> None:
        # 调用方持有 self._lock
        target = min(count, self.MAX_WORKERS)
        while self._target < target:
            thread = threading.Thread(target=self._worker, name=f"xadmin-sandbox-{self._target}", daemon=True)
            thread.start()
            self._workers.append(thread)
            self._target += 1

    def _worker(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=self._IDLE_POLL_SECONDS)
            except queue.Empty:
                with self._lock:
                    if self._stopping:
                        current = threading.current_thread()
                        self._workers = [item for item in self._workers if item is not current]
                        self._target = len(self._workers)
                        return
                continue
            with self._lock:
                self._busy += 1
            try:
                job()
            finally:
                with self._lock:
                    self._busy -= 1
                self._queue.task_done()

    def shutdown(self, *, wait: bool) -> None:
        with self._lock:
            self._stopping = True
            workers = list(self._workers)
        if not wait:
            return
        current = threading.current_thread()
        for worker in workers:
            if worker is not current:
                worker.join()


class InProcessSandbox:
    """进程内沙箱：并发闸门 + 超时 + 异常归一化 + 熔断。

    降级语义见 ``common.core.plugin.sandbox`` 模块 docstring。单次调用的 ``policy``
    控制超时、并发上限（按 ``key`` 分桶）与点级熔断阈值 / 冷却（``mode`` 字段只用于
    路由，进程内沙箱始终就地执行）。后台任务运行在有界 daemon 工作线程池中，池容量
    按调用策略的 ``max_concurrency`` 懒扩容；超时即归还并发名额，线程不可强杀。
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
        self._pool = _DaemonWorkerPool()

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def _start_task(
        self,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        slot: _Slot,
        *,
        workers: int,
    ) -> _Task:
        """把目标任务提交到有界 daemon 线程池；结束时归还名额并置完成事件。"""

        task = _Task()

        def _job() -> None:
            if task.cancelled.is_set():
                # 调用方已按超时返回：排队中的任务不得在之后延迟执行
                slot.release()
                task.done.set()
                return
            try:
                task.value = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 沙箱边界：把插件抛出的任意异常（含 SystemExit）带回调用方
                task.error = exc
            finally:
                slot.release()
                task.done.set()

        try:
            self._pool.submit(_job, workers=workers)
        except RuntimeError:
            slot.release()
            raise
        return task

    def execute(
        self,
        fn: Callable[..., Any],
        *args: Any,
        policy: SandboxPolicy | None = None,
        key: str = "",
        fallback: Any = _MISSING,
        bypass_breaker: bool = False,
        cleanup: bool = False,
        **kwargs: Any,
    ) -> SandboxResult:
        """在进程内沙箱执行 ``fn(*args, **kwargs)``（失败不抛，统一返回 :class:`SandboxResult`）。

        ``bypass_breaker=True`` 时不查询 / 不记录熔断状态（供生命周期清理回调使用，避免清理被
        业务熔断短路），仍受超时、并发上限与异常归一化约束。
        ``cleanup=True`` 时进一步使用独立并发桶（不与业务调用争抢名额）且不写入业务统计。
        """

        start = time.perf_counter()
        effective = policy or self._policy
        if not cleanup:
            self._stats.incr(key, "executed")
        if not bypass_breaker:
            self._breaker.configure(
                key,
                threshold=effective.circuit_breaker_threshold,
                reset_ms=effective.reset_ms,
            )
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
        bucket = f"cleanup:{key}" if cleanup else key
        permit = self._gate.acquire(effective.max_concurrency, bucket=bucket)
        if permit is None:
            result = _failure_result(
                error=f"并发已满：max_concurrency={effective.max_concurrency}",
                error_type="ConcurrencyLimit",
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
                busy=True,
            )
            return result if cleanup else self._finish(key, result, busy=True)
        result = self._run(
            fn, args, kwargs, effective, key, start, fallback, _Slot(permit), bypass_breaker=bypass_breaker
        )
        busy = result.error_type == "ConcurrencyLimit"
        return result if cleanup else self._finish(key, result, busy=busy)

    def _run(
        self,
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        policy: SandboxPolicy,
        key: str,
        start: float,
        fallback: Any,
        slot: _Slot,
        *,
        bypass_breaker: bool = False,
    ) -> SandboxResult:
        try:
            task = self._start_task(fn, args, kwargs, slot, workers=policy.max_concurrency)
        except _PoolSaturatedError as exc:
            return _failure_result(
                error=f"并发已满：{exc}（未进入排队，立即拒绝）",
                error_type="ConcurrencyLimit",
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
                busy=True,
            )
        except RuntimeError as exc:
            if not bypass_breaker:
                self._breaker.record_failure(key)
            return _failure_result(
                error=f"提交执行失败：{exc}",
                error_type=type(exc).__name__,
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
            )
        if not task.done.wait(policy.timeout_ms / 1000.0):
            task.cancelled.set()
            slot.release()
            if not bypass_breaker:
                self._breaker.record_failure(key)
            return _failure_result(
                error=(
                    f"执行超时：超过 {policy.timeout_ms} ms（并发名额已归还；尚未开始的排队任务会被取消，"
                    "正在运行的后台任务因 Python 线程不可强杀仍会继续运行到自然结束）"
                ),
                error_type="TimeoutError",
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
                timed_out=True,
            )
        if task.error is not None:
            if not bypass_breaker:
                self._breaker.record_failure(key)
            return _failure_result(
                error=f"{type(task.error).__name__}: {task.error}",
                error_type=type(task.error).__name__,
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
            )
        if not bypass_breaker:
            self._breaker.record_success(key)
        return SandboxResult(ok=True, value=task.value, elapsed_ms=_elapsed_ms(start), runner="inprocess")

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

    def contains(self, key: str) -> bool:
        """该键是否存在执行状态（统计 / 熔断 / 并发桶）。"""

        return self._stats.contains(key) or self._breaker.contains(key) or self._gate.contains(key)

    def discard(self, key_or_prefix: str | None = None, *, prefix: bool | None = None) -> None:
        """清理指定键 / 前缀（或全部）的统计、熔断与并发桶状态。"""

        self._stats.discard(key_or_prefix, prefix=prefix)
        self._breaker.discard(key_or_prefix, prefix=prefix)
        self._gate.discard(key_or_prefix, prefix=prefix)

    def shutdown(self, wait: bool = True) -> None:
        """等待在途后台任务结束（daemon 线程不阻塞进程退出；``wait=False`` 立即返回）。"""

        self._pool.shutdown(wait=wait)
