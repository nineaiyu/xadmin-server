#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""进程内沙箱：并发闸门 + 超时 + 异常归一化 + 熔断（公共入口见 ``sandbox.py``）。

后台执行使用内部管理的 **有界 daemon 工作线程池**：超时后调用线程立即返回，目标任务继续在
后台运行直至自然结束（Python 线程无法被强杀）；daemon 线程不会阻塞解释器退出。并发名额
由目标任务在结束（含超时后的自然结束）时归还。工作线程数按并发上限懒扩容并保持有界，
不会随超时任务无限增长。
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


class _Task:
    """一次后台执行的完成槽：结果 / 异常与完成事件。"""

    __slots__ = ("done", "value", "error")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class _DaemonWorkerPool:
    """有界 daemon 工作线程池：按并发上限懒扩容，空闲轮询退出，关闭后可重启。

    不使用 ``ThreadPoolExecutor``：其工作线程为非 daemon，解释器退出时会等待仍在运行的任务
    （例如超时后仍未结束的插件调用）从而卡住进程。
    """

    _IDLE_POLL_SECONDS = 0.05

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._target = 0
        self._stopping = False

    def submit(self, job: Callable[[], None], *, workers: int) -> None:
        """提交任务；必要时把工作线程扩容到 ``workers``（按历史最大并发度有界）。"""
        with self._lock:
            self._stopping = False
            self._grow(workers)
            self._queue.put(job)

    def _grow(self, count: int) -> None:
        # 调用方持有 self._lock
        while self._target < count:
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
            try:
                job()
            finally:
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

    降级语义见 ``common.core.plugin.sandbox`` 模块 docstring。熔断参数取自构造时的
    默认策略（或注入的 ``breaker``）；单次调用的 ``policy`` 控制超时与并发上限
    （``mode`` 字段只用于路由，进程内沙箱始终就地执行）。后台任务运行在有界 daemon
    工作线程池中，池容量按调用策略的 ``max_concurrency`` 懒扩容。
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
        semaphore: threading.BoundedSemaphore,
        *,
        workers: int,
    ) -> _Task:
        """把目标任务提交到有界 daemon 线程池；结束时归还名额并置完成事件。"""

        task = _Task()

        def _job() -> None:
            try:
                task.value = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 沙箱边界：把插件抛出的任意异常（含 SystemExit）带回调用方
                task.error = exc
            finally:
                semaphore.release()
                task.done.set()

        try:
            self._pool.submit(_job, workers=workers)
        except RuntimeError:
            semaphore.release()
            raise
        return task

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
            task = self._start_task(fn, args, kwargs, semaphore, workers=policy.max_concurrency)
        except RuntimeError as exc:
            self._breaker.record_failure(key)
            return _failure_result(
                error=f"提交执行失败：{exc}",
                error_type=type(exc).__name__,
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
            )
        if not task.done.wait(policy.timeout_ms / 1000.0):
            self._breaker.record_failure(key)
            return _failure_result(
                error=f"执行超时：超过 {policy.timeout_ms} ms",
                error_type="TimeoutError",
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
                timed_out=True,
            )
        if task.error is not None:
            if not isinstance(task.error, Exception):
                raise task.error
            self._breaker.record_failure(key)
            return _failure_result(
                error=f"{type(task.error).__name__}: {task.error}",
                error_type=type(task.error).__name__,
                elapsed_ms=_elapsed_ms(start),
                runner="inprocess",
                fallback=fallback,
            )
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

    def shutdown(self, wait: bool = True) -> None:
        """等待在途后台任务结束（daemon 线程不阻塞进程退出；``wait=False`` 立即返回）。"""

        self._pool.shutdown(wait=wait)
