#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程沙箱：经 ``sandbox_worker.py`` 做真进程隔离与硬超时（公共入口见 ``sandbox.py``）。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .sandbox_core import (
    _MISSING,
    CircuitBreaker,
    SandboxError,
    SandboxPolicy,
    SandboxResult,
    _ConcurrencyGate,
    _elapsed_ms,
    _failure_result,
    _record_stats,
    _Stats,
)

#: 子进程目标：``module.path:Attr`` / ``module.path:Class.method``
_TARGET_PATTERN = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)
#: 按源码文件加载目标函数时的属性路径：``func`` / ``Class.method``
_ATTR_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_WORKER_SCRIPT = Path(__file__).with_name("sandbox_worker.py")


def _validate_target(target: str) -> str:
    if not isinstance(target, str) or not _TARGET_PATTERN.match(target):
        raise SandboxError(f"非法子进程目标：{target!r}（应形如 module.path:function）")
    return target


def _validate_attr_target(target: str) -> str:
    if not isinstance(target, str) or not _ATTR_PATTERN.match(target):
        raise SandboxError(f"非法子进程目标属性：{target!r}（按源码加载时应形如 function / Class.method）")
    return target


def _as_path_text(value: Any, label: str) -> str:
    if not isinstance(value, (str, os.PathLike)):
        raise SandboxError(f"{label} 必须是路径字符串或 PathLike，得到 {type(value).__name__}")
    text = os.fspath(value)
    if not isinstance(text, str):
        raise SandboxError(f"{label} 必须解析为字符串路径")
    return text


def _normalize_args(args: Sequence[Any] | None) -> list[Any]:
    if args is None:
        return []
    if isinstance(args, (str, bytes, bytearray)) or not isinstance(args, Sequence):
        raise SandboxError(f"args 必须是位置参数序列（不能是 str / bytes / 映射），得到 {type(args).__name__}")
    return list(args)


def _normalize_kwargs(kwargs: Mapping[str, Any] | None) -> dict[str, Any]:
    if kwargs is None:
        return {}
    if not isinstance(kwargs, Mapping):
        raise SandboxError(f"kwargs 必须是关键字参数映射，得到 {type(kwargs).__name__}")
    normalized: dict[str, Any] = {}
    for name, value in kwargs.items():
        if not isinstance(name, str):
            raise SandboxError(f"kwargs 的键必须是字符串，得到 {name!r}")
        normalized[name] = value
    return normalized


def _encode_request(
    target: str,
    payload: Any,
    args: Sequence[Any] | None,
    kwargs: Mapping[str, Any] | None,
    policy: SandboxPolicy,
    *,
    module_file: str | os.PathLike[str] | None,
    module_source: str | None,
    module_root: str | os.PathLike[str] | None,
    adapt_arity: bool,
) -> bytes:
    if payload is not None and (args is not None or kwargs is not None):
        raise SandboxError("payload 与 args/kwargs 不能同时传入：单参数用 payload，多参数用 args/kwargs")
    loaded_by_file = module_file is not None or module_source is not None
    normalized = _validate_attr_target(target) if loaded_by_file else _validate_target(target)
    body: dict[str, Any] = {"target": normalized}
    if loaded_by_file:
        if module_source is not None and not isinstance(module_source, str):
            raise SandboxError(f"module_source 必须是源码字符串，得到 {type(module_source).__name__}")
        body["moduleFile"] = _as_path_text(module_file, "module_file") if module_file is not None else ""
        if module_source is not None:
            body["moduleSource"] = module_source
        if module_root is not None:
            body["moduleRoot"] = _as_path_text(module_root, "module_root")
    if adapt_arity:
        body["adaptArity"] = True
    if args is not None or kwargs is not None:
        body["args"] = _normalize_args(args)
        body["kwargs"] = _normalize_kwargs(kwargs)
    else:
        body["payload"] = payload
    body["memoryMb"] = policy.memory_mb
    body["cpuSeconds"] = policy.cpu_seconds
    try:
        return json.dumps(body, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SandboxError(f"子进程沙箱 payload / args / kwargs 必须可 JSON 序列化：{exc}") from exc


def _worker_env(extra_env: Mapping[str, str] | None) -> dict[str, str]:
    env = os.environ.copy()
    paths: list[str] = []
    for entry in [*sys.path, *env.get("PYTHONPATH", "").split(os.pathsep)]:
        if entry and entry not in paths:
            paths.append(entry)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update({str(name): str(value) for name, value in extra_env.items()})
    return env


class SubprocessSandbox:
    """子进程沙箱：经 ``sandbox_worker.py`` 以 stdin/stdout JSON 协议隔离执行目标函数。

    调用约定：``target`` 形如 ``"module.path:function"``（支持 ``module:Class.method``，
    worker 无参构造后取绑定方法）。参数两种互斥形态：

    - 旧单参数形态：位置参数 ``payload`` 为 JSON 值，作为唯一位置参数传入
      （``payload is None`` 时不传参）；
    - 多参数形态：仅传关键字参数 ``args``（位置参数序列）与 / 或 ``kwargs``（字符串键映射），
      在子进程中按 ``fn(*args, **kwargs)`` 调用（未传的一侧按空序列 / 空映射处理）。

    ``payload`` 非 ``None`` 且同时传入 ``args`` / ``kwargs`` 时抛 :class:`SandboxError`；
    参数不可 JSON 序列化或形态非法同样抛 :class:`SandboxError`。目标返回值须 JSON 可序列化，
    否则按 ``str(value)`` 返回。``extra_env`` 覆盖 / 追加子进程环境变量（默认继承当前环境，
    并把宿主 ``sys.path`` 并入 ``PYTHONPATH`` 以便导入插件模块）。

    可选 ``module_file`` / ``module_source`` / ``module_root`` 支持不经 ``import`` 而直接按
    插件入口源码加载目标函数（生命周期回调与快照回滚用），``adapt_arity=True`` 时按函数
    签名适配无参回调。

    超时立即 ``kill`` 子进程并回收；资源限制由 worker 按策略施加（非 POSIX 静默跳过）；
    降级语义见 ``common.core.plugin.sandbox`` 模块 docstring。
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

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def execute(
        self,
        target: str,
        payload: Any = None,
        *,
        args: Sequence[Any] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        policy: SandboxPolicy | None = None,
        key: str = "",
        fallback: Any = _MISSING,
        extra_env: Mapping[str, str] | None = None,
        module_file: str | os.PathLike[str] | None = None,
        module_source: str | None = None,
        module_root: str | os.PathLike[str] | None = None,
        adapt_arity: bool = False,
    ) -> SandboxResult:
        """在子进程中执行 ``target``；失败 / 超时 / 熔断 / 忙碌统一返回 :class:`SandboxResult`。

        ``payload`` 非 ``None`` 时按旧单参数协议传参（``None`` 表示无参），与 ``args`` /
        ``kwargs`` 互斥；传 ``args`` / ``kwargs`` 时按 ``fn(*args, **kwargs)`` 调用。
        参数形态 / 序列化非法抛 :class:`SandboxError`。

        ``module_file`` / ``module_source`` 非空时改为按插件源码加载目标函数：``target`` 为
        属性路径（如 ``on_load`` / ``Class.method``）；``module_file`` 为入口文件路径（
        ``module_source`` 给定时作为逻辑路径与编译文件名），``module_source`` 为源码内容，
        ``module_root`` 为插件根目录（加入 worker 导入搜索路径）。``adapt_arity=True`` 时
        worker 按目标签名适配：传入实参无法绑定时回退无参调用。
        """

        start = time.perf_counter()
        effective = policy or self._policy
        request = _encode_request(
            target,
            payload,
            args,
            kwargs,
            effective,
            module_file=module_file,
            module_source=module_source,
            module_root=module_root,
            adapt_arity=adapt_arity,
        )
        self._stats.incr(key, "executed")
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
                    runner="subprocess",
                    fallback=fallback,
                    circuit_open=True,
                ),
            )
        semaphore = self._gate.acquire(effective.max_concurrency, bucket=key)
        if semaphore is None:
            return self._finish(
                key,
                _failure_result(
                    error=f"并发已满：max_concurrency={effective.max_concurrency}",
                    error_type="ConcurrencyLimit",
                    elapsed_ms=_elapsed_ms(start),
                    runner="subprocess",
                    fallback=fallback,
                    busy=True,
                ),
                busy=True,
            )
        try:
            result = self._run_worker(request, effective, key, start, fallback, extra_env)
        finally:
            semaphore.release()
        return self._finish(key, result)

    def _run_worker(
        self,
        request: bytes,
        policy: SandboxPolicy,
        key: str,
        start: float,
        fallback: Any,
        extra_env: Mapping[str, str] | None,
    ) -> SandboxResult:
        proc = subprocess.Popen(
            [sys.executable, str(_WORKER_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_worker_env(extra_env),
        )
        try:
            try:
                stdout, stderr = proc.communicate(input=request, timeout=policy.timeout_ms / 1000.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.communicate(timeout=2)
                except subprocess.TimeoutExpired:  # pragma: no cover - kill 后不应再超时
                    proc.wait()
                self._breaker.record_failure(key)
                return _failure_result(
                    error=f"执行超时：超过 {policy.timeout_ms} ms",
                    error_type="TimeoutError",
                    elapsed_ms=_elapsed_ms(start),
                    runner="subprocess",
                    fallback=fallback,
                    timed_out=True,
                )
            return self._parse_output(stdout, stderr, proc.returncode, key, start, fallback)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def _parse_output(
        self,
        stdout: bytes,
        stderr: bytes,
        returncode: int,
        key: str,
        start: float,
        fallback: Any,
    ) -> SandboxResult:
        elapsed = _elapsed_ms(start)
        try:
            response = json.loads(stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            response = None
        if returncode == 0 and isinstance(response, dict) and isinstance(response.get("ok"), bool):
            if response["ok"]:
                self._breaker.record_success(key)
                return SandboxResult(ok=True, value=response.get("value"), elapsed_ms=elapsed, runner="subprocess")
            self._breaker.record_failure(key)
            return _failure_result(
                error=str(response.get("error") or "子进程目标执行失败"),
                error_type=str(response.get("errorType") or "SandboxWorkerError"),
                elapsed_ms=elapsed,
                runner="subprocess",
                fallback=fallback,
            )
        self._breaker.record_failure(key)
        stderr_text = stderr.decode("utf-8", errors="replace").strip()
        if stderr_text:
            error = f"子进程异常退出（returncode={returncode}）：{stderr_text[-500:]}"
        else:
            error = f"子进程输出非法 JSON（returncode={returncode}）"
        return _failure_result(
            error=error,
            error_type="SubprocessProtocolError",
            elapsed_ms=elapsed,
            runner="subprocess",
            fallback=fallback,
        )

    def _finish(self, key: str, result: SandboxResult, *, busy: bool = False) -> SandboxResult:
        _record_stats(self._stats, key, result, busy=busy)
        return result

    def record_result(self, key: str, result: SandboxResult, *, busy: bool = False) -> None:
        """登记外部子进程执行器（如持久 worker）产生的结果，保持统计与熔断口径一致。"""
        self._stats.incr(key, "executed")
        if result.ok:
            self._breaker.record_success(key)
        else:
            self._breaker.record_failure(key)
        self._finish(key, result, busy=busy)

    def stats(self, key: str | None = None) -> dict[str, int]:
        """执行统计快照（``key`` 为空返回聚合值）。"""

        return self._stats.snapshot(key)

    def reset(self, key: str | None = None) -> None:
        """清空统计与熔断状态（指定 ``key`` 只清该键）。"""

        self._stats.reset(key)
        self._breaker.reset(key)
