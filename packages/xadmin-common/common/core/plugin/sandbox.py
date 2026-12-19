#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件沙箱执行：进程内隔离、子进程硬隔离、熔断器与降级结果（公共入口）。

三层能力：

- :class:`InProcessSandbox`：进程内执行插件函数，提供并发上限（超出即忙碌降级）、
  超时（内部管理的 daemon 线程 + 完成事件等待，超时即返回且不阻塞进程退出）、异常归一化为
  :class:`SandboxResult` 与熔断保护；
- :class:`SubprocessSandbox`：真子进程执行（``sys.executable`` 运行
  ``sandbox_worker.py``，stdin/stdout JSON 协议；支持单 ``payload`` 旧形态与
  ``args`` / ``kwargs`` 多参数形态），提供硬超时（超时即 ``kill`` 子进程并回收）、
  可选 POSIX 资源限制（``memory_mb`` / ``cpu_seconds``，由 worker 经
  ``resource.setrlimit`` 施加，非 POSIX 或设置失败安静跳过）与同样的降级语义；
- :class:`SandboxManager`：按 ``plugin_id`` 复用熔断状态与统计的薄封装。

本模块同时是沙箱的公共入口：:class:`SandboxPolicy` / :class:`SandboxResult` /
:class:`CircuitBreaker` / :class:`InProcessSandbox` / :class:`SubprocessSandbox` 来自
``sandbox_core`` / ``sandbox_inprocess`` / ``sandbox_subprocess``，在此再导出
（同名重导出，对象身份不变）。

降级语义（两层一致，测试固定）::

    场景                          ok     degraded  timed_out  circuit_open
    正常返回                      True   False     False      False
    函数抛异常（无 fallback）     False  False     False      False
    函数超时（无 fallback）       False  False     True       False
    熔断打开拒绝（无 fallback）   False  True      False      True
    并发已满拒绝（无 fallback）   False  True      False      False
    上述任一失败「提供 fallback」 True   True      保留原因   保留原因

即 ``degraded=True`` 表示结果不是函数本次正常执行的产物：命中 fallback、因熔断或
并发上限被拒绝；异常与超时本身是函数失败（无 fallback 时 ``degraded=False``），
提供 fallback 时转为 ``ok=True, value=fallback, degraded=True`` 且保留 ``error`` /
``error_type`` / ``timed_out`` / ``circuit_open`` 说明降级原因。

统计口径（``stats()``）：``executed`` 调用次数；``succeeded`` 正常执行成功次数；
``failed`` 未拿到正常执行结果的次数（含异常 / 超时 / 熔断 / 并发拒绝 / 命中
fallback）；``timed_out`` / ``circuit_open`` / ``busy`` 为对应原因次数；``degraded``
为 ``degraded=True`` 的次数。

超时语义：

- ``InProcessSandbox`` 的 Python 线程无法被强杀，超时后立即返回并**当场归还并发名额**；
  后台线程是 daemon，解释器退出时不等待其结束，目标任务仍会在后台继续运行直至自然结束；
- ``SubprocessSandbox`` 超时按 POSIX 进程组 ``SIGKILL`` 回收并清理管道，不遗留同进程组子进程。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .sandbox_core import (
    _MISSING,
)
from .sandbox_core import (
    STAT_KEYS as STAT_KEYS,
)
from .sandbox_core import (
    CircuitBreaker as CircuitBreaker,
)
from .sandbox_core import (
    SandboxError as SandboxError,
)
from .sandbox_core import (
    SandboxPolicy as SandboxPolicy,
)
from .sandbox_core import (
    SandboxResult as SandboxResult,
)
from .sandbox_inprocess import (
    InProcessSandbox as InProcessSandbox,
)
from .sandbox_subprocess import (
    SubprocessSandbox as SubprocessSandbox,
)

__all__ = [
    "STAT_KEYS",
    "CircuitBreaker",
    "InProcessSandbox",
    "SandboxError",
    "SandboxManager",
    "SandboxPolicy",
    "SandboxResult",
    "SubprocessSandbox",
    "discard_sandbox_state",
    "get_sandbox_manager",
    "reset_sandbox_manager",
]


def _discard_runner_state(runner: Any, key_or_prefix: str | None, *, prefix: bool | None) -> None:
    for attr in ("_stats", "_gate"):
        state = getattr(runner, attr, None)
        discard = getattr(state, "discard", None)
        if callable(discard):
            discard(key_or_prefix, prefix=prefix)


class SandboxManager:
    """沙箱薄封装：以 ``plugin_id`` 作为熔断 / 统计键复用进程内与子进程沙箱。"""

    def __init__(
        self,
        policy: SandboxPolicy | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._policy = policy or SandboxPolicy()
        self._breaker = CircuitBreaker(
            threshold=self._policy.circuit_breaker_threshold,
            reset_ms=self._policy.reset_ms,
            clock=clock,
        )
        self._inprocess = InProcessSandbox(self._policy, breaker=self._breaker)
        self._subprocess = SubprocessSandbox(self._policy, breaker=self._breaker)

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def execute(
        self,
        plugin_id: str,
        fn: Callable[..., Any],
        *args: Any,
        policy: SandboxPolicy | None = None,
        fallback: Any = _MISSING,
        bypass_breaker: bool = False,
        cleanup: bool = False,
        **kwargs: Any,
    ) -> SandboxResult:
        """以 ``plugin_id`` 为键在进程内沙箱执行 ``fn``。"""

        return self._inprocess.execute(
            fn,
            *args,
            policy=policy or self._policy,
            key=plugin_id,
            fallback=fallback,
            bypass_breaker=bypass_breaker,
            cleanup=cleanup,
            **kwargs,
        )

    def execute_cleanup(
        self,
        plugin_id: str,
        fn: Callable[..., Any],
        *args: Any,
        policy: SandboxPolicy | None = None,
        fallback: Any = _MISSING,
        **kwargs: Any,
    ) -> SandboxResult:
        """生命周期清理回调专用执行：跳过熔断 / 业务统计与业务并发桶，保留超时与异常归一化。"""

        return self.execute(
            plugin_id,
            fn,
            *args,
            policy=policy,
            fallback=fallback,
            bypass_breaker=True,
            cleanup=True,
            **kwargs,
        )

    def execute_subprocess(
        self,
        plugin_id: str,
        target: str,
        payload: Any = None,
        *,
        policy: SandboxPolicy | None = None,
        fallback: Any = _MISSING,
        extra_env: Mapping[str, str] | None = None,
        args: Sequence[Any] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        module_file: str | None = None,
        module_source: str | None = None,
        module_root: str | None = None,
        adapt_arity: bool = False,
        cleanup: bool = False,
    ) -> SandboxResult:
        """以 ``plugin_id`` 为键在子进程沙箱执行 ``target``（支持 args/kwargs 与源码加载协议）。"""

        return self._subprocess.execute(
            target,
            payload,
            policy=policy or self._policy,
            key=plugin_id,
            fallback=fallback,
            extra_env=extra_env,
            args=args,
            kwargs=kwargs,
            module_file=module_file,
            module_source=module_source,
            module_root=module_root,
            adapt_arity=adapt_arity,
            cleanup=cleanup,
        )

    def record_subprocess_result(self, plugin_id: str, result: SandboxResult, *, busy: bool = False) -> None:
        """登记持久 worker 等外部子进程执行结果（供统计 / 健康快照口径对齐）。"""

        self._subprocess.record_result(plugin_id, result, busy=busy)

    def health_snapshot(self) -> dict[str, Any]:
        """健康快照：当前策略、熔断状态与两层沙箱统计（供插件健康检查 / 运维探针）。"""

        policy = self._policy
        return {
            "policy": {
                "mode": policy.mode,
                "timeout_ms": policy.timeout_ms,
                "max_concurrency": policy.max_concurrency,
                "circuit_breaker_threshold": policy.circuit_breaker_threshold,
                "reset_ms": policy.reset_ms,
                "memory_mb": policy.memory_mb,
                "cpu_seconds": policy.cpu_seconds,
            },
            "circuits": self._breaker.snapshot(),
            "inprocess": self._inprocess.stats(),
            "subprocess": self._subprocess.stats(),
        }

    def reset(self, plugin_id: str | None = None) -> None:
        """清空熔断状态与统计（指定 ``plugin_id`` 只清该键）。"""

        self._inprocess.reset(plugin_id)
        self._subprocess.reset(plugin_id)

    def discard(self, key_or_prefix: str | None = None, *, prefix: bool | None = None) -> None:
        """清理执行状态（统计 / 熔断 / 并发桶；``None`` 全清，``prefix=None`` 时精确键未命中按前缀匹配）。"""

        effective_prefix = prefix
        if effective_prefix is None and key_or_prefix is not None:
            # 两层沙箱共用熔断器：先统一判定精确 / 前缀语义，避免第一次清理后第二次误按前缀扩大清理范围
            inprocess_contains = getattr(self._inprocess, "contains", None)
            subprocess_contains = getattr(self._subprocess, "contains", None)
            exact = bool(inprocess_contains and inprocess_contains(key_or_prefix)) or bool(
                subprocess_contains and subprocess_contains(key_or_prefix)
            )
            effective_prefix = not exact
        self._inprocess.discard(key_or_prefix, prefix=effective_prefix)
        subprocess_discard = getattr(self._subprocess, "discard", None)
        if callable(subprocess_discard):
            subprocess_discard(key_or_prefix, prefix=effective_prefix)
        else:  # 兼容自定义子进程沙箱实现
            _discard_runner_state(self._subprocess, key_or_prefix, prefix=effective_prefix)

    def shutdown(self, wait: bool = True) -> None:
        """等待在途后台线程结束（daemon 线程不阻塞进程退出）。"""

        self._inprocess.shutdown(wait=wait)


_MANAGER_LOCK = threading.Lock()
_MANAGER: SandboxManager | None = None


def discard_sandbox_state(manager: Any, key: str | None = None, *, prefix: bool | None = False) -> None:
    """尽力清理指定管理器的沙箱执行状态（默认精确匹配；管理器未实现 ``discard`` 时静默跳过）。"""

    discard = getattr(manager, "discard", None)
    if callable(discard):
        try:
            discard(key, prefix=prefix)
        except TypeError:  # 兼容仅接受单个键参数的旧式 / 测试管理器
            discard(key)


def get_sandbox_manager(policy: SandboxPolicy | None = None) -> SandboxManager:
    """进程级默认沙箱管理器（``policy`` 仅在首次创建时生效）。"""

    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = SandboxManager(policy)
        return _MANAGER


def reset_sandbox_manager() -> None:
    """丢弃进程级默认管理器并不等待其在途后台线程（测试隔离用）。"""

    global _MANAGER
    with _MANAGER_LOCK:
        manager = _MANAGER
        _MANAGER = None
    if manager is not None:
        manager.shutdown(wait=False)
