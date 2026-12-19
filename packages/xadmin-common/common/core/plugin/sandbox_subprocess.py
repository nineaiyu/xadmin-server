#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程沙箱：经 ``sandbox_worker.py`` 做真进程隔离与硬超时（公共入口见 ``sandbox.py``）。"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .lifecycle_worker_env import (
    HOST_BLOCKED_MODULES_ENV,
    HOST_BLOCKED_ROOTS_ENV,
    host_import_boundary,
    worker_command,
)
from .lifecycle_worker_env import _worker_env as _lifecycle_worker_env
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
#: 超时 / 异常回收时等待子进程退出的短超时（秒）
_REAP_TIMEOUT_SECONDS = 1.0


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
    trusted_host_imports: bool = False,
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
    if trusted_host_imports:
        body["trustedHostImports"] = True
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


def _worker_env(
    extra_env: Mapping[str, str] | None,
    *,
    module_root: str | Path | None = None,
    package_id: str = "",
) -> dict[str, str]:
    """构造一次性 worker 子进程最小环境：白名单 + 宿主 ``sys.path`` 组成的 ``PYTHONPATH`` + ``extra_env``.

    不继承宿主 ``os.environ`` 中的密钥等敏感变量，也不继承宿主 ``PYTHONPATH`` 环境变量；
    仅在提供 ``module_root`` 时注入隔离数据目录（``XADMIN_PLUGIN_DATA_DIR`` / ``HOME`` / ``TMPDIR``）。
    动态收集宿主应用边界并经内部环境变量传入 worker（覆盖 ``extra_env`` 同名键，worker 读取后移除）。
    """
    env = _lifecycle_worker_env(module_root, package_id)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(entry for entry in sys.path if entry))
    if extra_env:
        env.update({str(name): str(value) for name, value in extra_env.items()})
    blocked_modules, blocked_roots = host_import_boundary()
    env[HOST_BLOCKED_MODULES_ENV] = os.pathsep.join(blocked_modules)
    env[HOST_BLOCKED_ROOTS_ENV] = os.pathsep.join(blocked_roots)
    return env


def _resolve_worker_root(
    module_file: str | os.PathLike[str] | None,
    module_root: str | os.PathLike[str] | None,
) -> Path | None:
    """解析一次性 worker 的插件根：显式 ``module_root`` 优先，其次源码入口文件所在目录。"""
    if module_root is not None:
        return Path(_as_path_text(module_root, "module_root"))
    if module_file is not None:
        parent = Path(_as_path_text(module_file, "module_file")).parent
        return parent if str(parent) not in ("", ".") else Path.cwd()
    return None


def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
    """关闭子进程管道（幂等；避免遗留打开的文件描述符）。"""
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    """终止子进程所在进程组（POSIX 按进程组 ``SIGKILL``，非 POSIX 或失败时回退 ``proc.kill``）。"""
    if os.name == "posix":
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            # 父进程 wait 回收后进程组组长已不存在，但 start_new_session 下进程组 id 仍等于 pid
            pgid = proc.pid
        try:
            os.killpg(pgid, signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _terminate_worker(proc: subprocess.Popen[bytes]) -> None:
    """结束一次性 worker 及其整个进程组，短超时回收管道并等待退出（孙进程不再泄漏）。"""
    _kill_process_group(proc)
    try:
        proc.communicate(timeout=_REAP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # 孙进程若脱离进程组仍持有管道：关闭管道后只等待子进程本身，避免无限阻塞
        _close_pipes(proc)
        try:
            proc.wait(timeout=_REAP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL 后不应再超时
            pass
    except (OSError, ValueError):
        _close_pipes(proc)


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
    否则按 ``str(value)`` 返回。子进程只继承最小环境白名单（并把宿主 ``sys.path`` 并入
    ``PYTHONPATH``），不继承宿主密钥等敏感变量；``extra_env`` 覆盖 / 追加子进程环境变量。

    可选 ``module_file`` / ``module_source`` / ``module_root`` 支持不经 ``import`` 而直接按
    插件入口源码加载目标函数（生命周期回调与快照回滚用），``adapt_arity=True`` 时按函数
    签名适配无参回调。worker 启动复用持久 worker 的 wrapper / bwrap 隔离选择，并在
    ``sys.meta_path`` 拦截宿主顶层模块导入与宿主目录下的模块（动态边界来自 Django 应用
    注册表 / 内核包 / 配置目录，随环境变量传入且目标运行前移除）；``trusted_host_imports=True``
    仅供受信调用方显式放行（默认关闭，插件上下文不暴露该开关）。

    超时立即按进程组 ``SIGKILL`` 子进程及孙进程并回收管道；资源限制由 worker 按策略施加
    （非 POSIX 静默跳过）；降级语义见 ``common.core.plugin.sandbox`` 模块 docstring。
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
        cleanup: bool = False,
        trusted_host_imports: bool = False,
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
        ``cleanup=True`` 时跳过熔断与统计并使用独立并发桶（生命周期清理回调专用）；
        ``trusted_host_imports=True`` 时为受信调用方跳过宿主导入拦截（默认关闭，插件上下文不暴露）。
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
            trusted_host_imports=trusted_host_imports,
        )
        if not cleanup:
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
        bucket = f"cleanup:{key}" if cleanup else key
        semaphore = self._gate.acquire(effective.max_concurrency, bucket=bucket)
        if semaphore is None:
            result = _failure_result(
                error=f"并发已满：max_concurrency={effective.max_concurrency}",
                error_type="ConcurrencyLimit",
                elapsed_ms=_elapsed_ms(start),
                runner="subprocess",
                fallback=fallback,
                busy=True,
            )
            return result if cleanup else self._finish(key, result, busy=True)
        loaded_by_file = module_file is not None or module_source is not None
        worker_root = _resolve_worker_root(module_file, module_root) if loaded_by_file else None
        try:
            result = self._run_worker(
                request,
                effective,
                key,
                start,
                fallback,
                extra_env,
                module_root=worker_root,
                package_id=key,
                cleanup=cleanup,
            )
        finally:
            semaphore.release()
        return result if cleanup else self._finish(key, result)

    def _run_worker(
        self,
        request: bytes,
        policy: SandboxPolicy,
        key: str,
        start: float,
        fallback: Any,
        extra_env: Mapping[str, str] | None,
        *,
        module_root: Path | None = None,
        package_id: str = "",
        cleanup: bool = False,
    ) -> SandboxResult:
        command = worker_command(_WORKER_SCRIPT, module_root, package_id)
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_worker_env(extra_env, module_root=module_root, package_id=package_id),
            start_new_session=os.name == "posix",
        )
        try:
            try:
                stdout, stderr = proc.communicate(input=request, timeout=policy.timeout_ms / 1000.0)
            except subprocess.TimeoutExpired:
                _terminate_worker(proc)
                if not cleanup:
                    self._breaker.record_failure(key)
                return _failure_result(
                    error=f"执行超时：超过 {policy.timeout_ms} ms",
                    error_type="TimeoutError",
                    elapsed_ms=_elapsed_ms(start),
                    runner="subprocess",
                    fallback=fallback,
                    timed_out=True,
                )
            return self._parse_output(stdout, stderr, proc.returncode, key, start, fallback, cleanup=cleanup)
        finally:
            if proc.poll() is None:
                _terminate_worker(proc)
            _close_pipes(proc)

    def _parse_output(
        self,
        stdout: bytes,
        stderr: bytes,
        returncode: int,
        key: str,
        start: float,
        fallback: Any,
        *,
        cleanup: bool = False,
    ) -> SandboxResult:
        elapsed = _elapsed_ms(start)
        try:
            response = json.loads(stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            response = None
        if returncode == 0 and isinstance(response, dict) and isinstance(response.get("ok"), bool):
            if response["ok"]:
                if not cleanup:
                    self._breaker.record_success(key)
                return SandboxResult(ok=True, value=response.get("value"), elapsed_ms=elapsed, runner="subprocess")
            if not cleanup:
                self._breaker.record_failure(key)
            return _failure_result(
                error=str(response.get("error") or "子进程目标执行失败"),
                error_type=str(response.get("errorType") or "SandboxWorkerError"),
                elapsed_ms=elapsed,
                runner="subprocess",
                fallback=fallback,
            )
        if not cleanup:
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

    def contains(self, key: str) -> bool:
        """该键是否存在执行状态（统计 / 熔断 / 并发桶）。"""

        return self._stats.contains(key) or self._breaker.contains(key) or self._gate.contains(key)

    def discard(self, key_or_prefix: str | None = None, *, prefix: bool | None = None) -> None:
        """清理执行状态（统计 / 熔断 / 并发桶；``None`` 全清，``prefix=None`` 时精确键未命中按前缀匹配）。"""

        self._stats.discard(key_or_prefix, prefix=prefix)
        self._breaker.discard(key_or_prefix, prefix=prefix)
        self._gate.discard(key_or_prefix, prefix=prefix)
