#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""持久子进程插件 worker 的宿主侧管理：进程生命周期、JSON lines RPC 与硬超时清理。

每个 ``sandbox.mode == "subprocess"`` 插件在启用 / 装载时启动一个
``lifecycle_worker_server.py`` 持久子进程并加载入口模块；后续 ``on_load`` / ``on_enable``
/ ``on_disable`` / ``on_unload`` / ``handle_hook`` 均经同一 worker 进程的 JSON lines
请求复用同一模块对象，跨回调模块级状态（计数器、缓存、连接池等）保留。每次 RPC 受插件
``SandboxPolicy.timeout_ms`` 硬超时约束：超时立即按进程组 ``SIGKILL`` 回收 worker 并
标记失效，后续装载 / 启用可重新启动新 worker（新进程得到全新模块状态）。worker 崩溃、
非法输出、启动失败或回调异常统一转为失败结果 / 异常，由生命周期层隔离并清理，不遗留
僵尸进程；worker 的 pid / 存活 / 代次 / 重启次数通过 :meth:`info` 暴露。
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from common.core.plugin.lifecycle_host_protocol import (
    build_host_call_response,
    encode_host_call_response,
)
from common.core.plugin.lifecycle_worker_env import (
    WORKER_DATA_DIR_ROOT_ENV as WORKER_DATA_DIR_ROOT_ENV,
)
from common.core.plugin.lifecycle_worker_env import (
    WORKER_ISOLATION_ENV as WORKER_ISOLATION_ENV,
)
from common.core.plugin.lifecycle_worker_env import (
    WORKER_SCRIPT as WORKER_SCRIPT,
)
from common.core.plugin.lifecycle_worker_env import (
    WORKER_WRAPPER_ENV as WORKER_WRAPPER_ENV,
)
from common.core.plugin.lifecycle_worker_env import (
    _worker_command,
    _worker_env,
)
from common.core.plugin.sandbox import SandboxPolicy, SandboxResult

#: worker 结果运行器标识
WORKER_RUNNER = "persistent-worker"


class PersistentWorkerError(RuntimeError):
    """持久 worker 启动 / 协议 / 传输错误基类。"""


class WorkerTransportError(PersistentWorkerError):
    """worker 传输层错误（超时 / 崩溃 / 协议不匹配 / 非法输出）。"""

    def __init__(self, message: str, *, error_type: str = "WorkerProtocolError", timed_out: bool = False) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.timed_out = timed_out


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 3)


def _exit_hint(exit_code: int | None) -> str:
    """worker 被内核信号终止（如 -24 SIGXCPU / -9 SIGKILL）时的资源配额可能原因提示."""

    if exit_code in (-24, -9, -11, -6):
        return (
            "（可能原因：CPU/内存配额（memoryMb / 外部资源限制）耗尽、OOM 或进程崩溃；"
            "请检查插件内存占用与 sandbox.memoryMb 配置）"
        )
    return ""


class PersistentPluginWorker:
    """单个插件的持久子进程 worker（宿主侧句柄，线程安全）。"""

    def __init__(self, package_id: str, policy: SandboxPolicy) -> None:
        self.package_id = package_id
        self._policy = policy
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._reader_threads: list[threading.Thread] = []
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._request_seq = 0
        self._generation = 0
        self._pid = 0
        self._last_exit_code: int | None = None
        self._module_file: Path | None = None
        self._module_root: Path | None = None
        self.callbacks: tuple[str, ...] = ()
        self._host_call_handler: Callable[[str, dict[str, Any]], Any] | None = None
        self._exchange_depth = 0
        self._exchange_thread: int | None = None

    def set_host_call_handler(self, handler: Callable[[str, dict[str, Any]], Any] | None) -> None:
        """绑定 / 清除 worker 发起 host_call 时的宿主处理器。"""
        with self._lock:
            self._host_call_handler = handler

    # ------------------------------------------------------------ 只读状态

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def restarts(self) -> int:
        return max(self._generation - 1, 0)

    @property
    def module_root(self) -> Path | None:
        return self._module_root

    def info(self) -> dict[str, Any]:
        """JSON 友好的 worker 状态快照（pid / alive / generation / restarts / callbacks）。"""
        proc = self._proc
        exit_code = proc.poll() if proc is not None else self._last_exit_code
        alive = self.alive
        return {
            "mode": "persistent",
            "active": alive,
            "alive": alive,
            "pid": self._pid,
            "generation": self._generation,
            "restarts": self.restarts,
            "exit_code": exit_code,
            "callbacks": list(self.callbacks),
        }

    # ------------------------------------------------------------ 启动 / 停止

    def ensure_started(self, *, module_file: Path, module_root: Path, policy: SandboxPolicy | None = None) -> None:
        """确保 worker 存活并已加载插件入口；已存活时直接复用（不改模块状态）。"""
        with self._lock:
            if policy is not None:
                self._policy = policy
            if self.alive:
                return
            self._spawn(Path(module_file), Path(module_root))

    def _spawn(self, module_file: Path, module_root: Path) -> None:
        self._finalize_stop()
        self._queue = queue.Queue()
        self._stderr_tail.clear()
        self._request_seq = 0
        cwd = str(module_root) if module_root.is_dir() else None
        try:
            proc = subprocess.Popen(
                _worker_command(module_root, self.package_id),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=_worker_env(module_root, self.package_id),
                text=True,
                encoding="utf-8",
                bufsize=1,
                start_new_session=os.name == "posix",
            )
        except OSError as exc:
            raise PersistentWorkerError(f"插件 worker 启动失败：{exc}") from exc
        self._proc = proc
        self._pid = proc.pid
        self._generation += 1
        self._module_file = module_file
        self._module_root = module_root
        self._start_readers(proc, self._queue)
        try:
            response = self._exchange(
                {
                    "op": "load",
                    "module_file": str(module_file),
                    "module_root": str(module_root),
                    "memory_mb": self._policy.memory_mb,
                    "cpu_seconds": self._policy.cpu_seconds,
                },
                timeout_ms=self._policy.timeout_ms,
            )
            if response.get("ok") is not True:
                raise PersistentWorkerError(f"插件 worker 加载入口失败：{response.get('error') or '未知错误'}")
            value = response.get("value")
            raw_callbacks = value.get("callbacks") if isinstance(value, dict) else []
            self.callbacks = tuple(str(name) for name in raw_callbacks) if isinstance(raw_callbacks, list) else ()
        except BaseException:  # noqa: BLE001 worker 启动 / 加载失败统一清理进程后上抛（含 SystemExit）
            self._finalize_stop()
            raise

    def _start_readers(self, proc: subprocess.Popen[str], out_queue: queue.Queue[str | None]) -> None:
        def read_stdout() -> None:
            stream = proc.stdout
            if stream is None:
                out_queue.put(None)
                return
            try:
                for line in stream:
                    if line:
                        out_queue.put(line)
            except (OSError, ValueError):
                pass
            finally:
                out_queue.put(None)

        def drain_stderr() -> None:
            stream = proc.stderr
            if stream is None:
                return
            try:
                for line in stream:
                    if line:
                        self._stderr_tail.append(line.strip())
            except (OSError, ValueError):
                pass

        threads = [
            threading.Thread(target=read_stdout, name=f"xadmin-plugin-worker-out-{proc.pid}", daemon=True),
            threading.Thread(target=drain_stderr, name=f"xadmin-plugin-worker-err-{proc.pid}", daemon=True),
        ]
        for thread in threads:
            thread.start()
        self._reader_threads = threads

    def _exchange(self, request: dict[str, Any], *, timeout_ms: int) -> dict[str, Any]:
        """发送一条 JSON lines 请求并等待对应响应（超时 / 崩溃 / 非法输出统一抛错）。"""
        if self._exchange_depth > 0:
            raise PersistentWorkerError(
                f"插件 {self.package_id} 的 worker 正在执行请求（线程 {self._exchange_thread}），禁止重入调用"
            )
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise WorkerTransportError("插件 worker 未运行", error_type="WorkerNotRunning")
        self._exchange_depth += 1
        self._exchange_thread = threading.get_ident()
        try:
            self._request_seq += 1
            request_id = self._request_seq
            payload = dict(request)
            payload["id"] = request_id
            try:
                line = json.dumps(payload, ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                raise PersistentWorkerError(f"插件 worker 请求不可 JSON 序列化：{exc}") from exc
            try:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                self._abort()
                raise WorkerTransportError(f"写入插件 worker 失败：{exc}") from exc
            return self._wait_response(timeout_ms)
        finally:
            self._exchange_depth -= 1
            if self._exchange_depth == 0:
                self._exchange_thread = None

    def _wait_response(self, timeout_ms: int) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._abort()
                raise WorkerTransportError(
                    f"执行超时：超过 {timeout_ms} ms",
                    error_type="TimeoutError",
                    timed_out=True,
                )
            try:
                item = self._queue.get(timeout=remaining)
            except queue.Empty:
                self._abort()
                raise WorkerTransportError(
                    f"执行超时：超过 {timeout_ms} ms",
                    error_type="TimeoutError",
                    timed_out=True,
                ) from None
            if item is None:
                exit_code = self._exit_code()
                self._abort()
                tail = " | ".join(self._stderr_tail)[-500:]
                suffix = f"：{tail}" if tail else ""
                raise WorkerTransportError(
                    f"插件 worker 异常退出（returncode={exit_code}）{_exit_hint(exit_code)}{suffix}",
                    error_type="WorkerProtocolError",
                )
            try:
                response = json.loads(item)
            except json.JSONDecodeError as exc:
                self._abort()
                raise WorkerTransportError(
                    f"插件 worker 输出非法 JSON：{item[:200]}",
                    error_type="WorkerProtocolError",
                ) from exc
            if isinstance(response, dict) and response.get("type") == "host_call":
                self._answer_host_call(response)
                continue
            if not isinstance(response, dict) or response.get("id") != self._request_seq:
                self._abort()
                raise WorkerTransportError("插件 worker 响应协议不匹配", error_type="WorkerProtocolError")
            return response

    def _answer_host_call(self, message: dict[str, Any]) -> None:
        """处理 worker 发起的 host_call：写回结果 / 错误响应并继续等待原请求。"""
        payload = build_host_call_response(self._host_call_handler, message)
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise WorkerTransportError("插件 worker 未运行，无法回复 host_call", error_type="WorkerNotRunning")
        try:
            proc.stdin.write(encode_host_call_response(payload) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            self._abort()
            raise WorkerTransportError(f"回复插件 worker host_call 失败：{exc}") from exc

    def call(self, name: str, args: list[Any] | None = None, *, adapt_arity: bool = True) -> SandboxResult:
        """调用已加载插件的生命周期回调（失败 / 超时返回 ``SandboxResult``）。"""
        start = time.perf_counter()
        with self._lock:
            try:
                response = self._exchange(
                    {
                        "op": "call",
                        "name": name,
                        "args": list(args or []),
                        "adapt_arity": adapt_arity,
                    },
                    timeout_ms=self._policy.timeout_ms,
                )
            except PersistentWorkerError as exc:
                timed_out = isinstance(exc, WorkerTransportError) and exc.timed_out
                error_type = exc.error_type if isinstance(exc, WorkerTransportError) else "WorkerProtocolError"
                return SandboxResult(
                    ok=False,
                    error=str(exc),
                    error_type=error_type,
                    timed_out=timed_out,
                    elapsed_ms=_elapsed_ms(start),
                    runner=WORKER_RUNNER,
                )
            elapsed = _elapsed_ms(start)
            if response.get("ok") is True:
                return SandboxResult(ok=True, value=response.get("value"), elapsed_ms=elapsed, runner=WORKER_RUNNER)
            return SandboxResult(
                ok=False,
                error=str(response.get("error") or "插件回调执行失败"),
                error_type=str(response.get("error_type") or "WorkerCallbackError"),
                elapsed_ms=elapsed,
                runner=WORKER_RUNNER,
            )

    def invoke(
        self,
        function: str,
        args: Sequence[Any] | None = None,
        kwargs: Mapping[str, Any] | None = None,
    ) -> Any:
        """调用入口模块导出的顶层函数（失败 / 超时 / 崩溃抛 ``PersistentWorkerError``）。

        参数经 JSON 往返规范化（不可序列化值按 ``default=str`` 处理），返回值由 worker
        按 JSON 序列化回传；超时 / 崩溃经 ``WorkerTransportError`` 抛出并回收进程。
        """
        if not isinstance(function, str) or not function:
            raise PersistentWorkerError("插件函数名必须是非空字符串")
        try:
            normalized = json.loads(
                json.dumps(
                    {
                        "args": list(args) if args is not None else [],
                        "kwargs": dict(kwargs) if kwargs is not None else {},
                    },
                    ensure_ascii=False,
                    default=str,
                )
            )
        except (TypeError, ValueError) as exc:
            raise PersistentWorkerError(f"插件函数 {function} 参数不可 JSON 序列化：{exc}") from exc
        with self._lock:
            response = self._exchange(
                {
                    "op": "invoke",
                    "function": function,
                    "args": normalized["args"],
                    "kwargs": normalized["kwargs"],
                },
                timeout_ms=self._policy.timeout_ms,
            )
        if response.get("ok") is True:
            return response.get("value")
        error = response.get("error") or "未知错误"
        raise PersistentWorkerError(f"插件函数 {function} 执行失败：{error}")

    def shutdown(self) -> None:
        """优雅停止 worker（尽力发送 shutdown 后等待退出，超时强杀并清理子进程）。幂等。"""
        with self._lock:
            proc = self._proc
            if proc is None:
                self.callbacks = ()
                return
            if proc.poll() is None:
                try:
                    self._exchange({"op": "shutdown"}, timeout_ms=min(self._policy.timeout_ms, 500))
                except PersistentWorkerError:
                    pass
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            self._finalize_stop()
            self.callbacks = ()
            self._module_file = None
            self._module_root = None

    def _exit_code(self) -> int | None:
        proc = self._proc
        if proc is None:
            return self._last_exit_code
        code = proc.poll()
        if code is None:
            try:
                code = proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                code = proc.poll()
        return code if code is not None else self._last_exit_code

    def _abort(self) -> None:
        self._kill_process()
        self._finalize_stop()

    def _kill_process(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            else:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        self._last_exit_code = proc.poll()

    def _finalize_stop(self) -> None:
        self._kill_process()
        proc = self._proc
        if proc is not None:
            self._last_exit_code = proc.poll() if proc.poll() is not None else self._last_exit_code
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
        for thread in self._reader_threads:
            thread.join(timeout=1.0)
        self._reader_threads = []
        self._proc = None
