#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一扩展门面（ExtensionHub）.

业务消费点与插件注册面统一经本门面访问扩展点注册表与能力注册表：

- 扩展点调用（``call`` / ``call_first`` / ``chain``）统一透传 ``context`` 与 ``executor``
  （沙箱执行器），异常隔离语义与注册表一致；
- 注册 / 卸载、能力登记 / 查询收敛到同一入口，便于测试注入自定义注册表；
- ``get_extension_hub()`` 提供线程安全的进程级单例（懒创建，导入期不加载业务模型）。
"""

import os
import threading
from collections.abc import Callable, Mapping
from typing import Any

from common.core.capability import get_capability as _get_capability
from common.core.capability import register_capability as _register_capability
from common.core.plugin.extension_point_models import _accepts_context
from common.core.plugin.extension_points import (
    ExtensionCallReport,
    ExtensionContribution,
    ExtensionPointRegistry,
    _accepts_contribution_id,
    get_extension_registry,
)
from common.settings_contract import kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)

#: 沙箱执行器默认使用的熔断 / 统计键前缀
_SANDBOX_KEY_PREFIX = "extension."
#: 慢调用告警阈值（毫秒）
_SLOW_CALL_WARN_MS = 1000.0
#: ``metadata["execution"]`` 中不参与沙箱策略构造的键（小写）
_EXECUTION_NON_POLICY_KEYS = frozenset({"executor", "breakerscope", "fallback"})
#: ``metadata["execution"]`` 策略键归一（小写 → ``SandboxPolicy.from_mapping`` 可识别键）
_EXECUTION_POLICY_KEYS = {
    "mode": "mode",
    "timeoutms": "timeoutMs",
    "timeout_ms": "timeout_ms",
    "maxconcurrency": "maxConcurrency",
    "max_concurrency": "max_concurrency",
    "circuitbreaker": "circuit_breaker_threshold",
    "circuitbreakerthreshold": "circuit_breaker_threshold",
    "circuit_breaker_threshold": "circuit_breaker_threshold",
    "resetms": "resetMs",
    "reset_ms": "reset_ms",
    "memorymb": "memoryMb",
    "memory_mb": "memory_mb",
    "cpuseconds": "cpuSeconds",
    "cpu_seconds": "cpu_seconds",
}
#: 应急旁路环境变量 / Django 配置项名（逗号或空白分隔的扩展点 id）
DISABLED_EXTENSION_POINTS_ENV = "XADMIN_DISABLED_EXTENSION_POINTS"
_UNSET: Any = object()


def _execution_key(point_id: Any, contribution_id: Any = "") -> str:
    """扩展贡献的沙箱执行状态键（与默认执行器、清理入口共用同一口径）。"""

    return f"{_SANDBOX_KEY_PREFIX}{point_id}.{contribution_id or '_'}"


def disabled_extension_points() -> frozenset[str]:
    """读取应急旁路禁用的扩展点集合（环境变量 + Django settings，懒读取）.

    每次调用重读配置：应急旁路即时生效是有意特性（与启动期解析的模块 / 路由开关口径区分）。
    """
    names: set[str] = set()
    raw = os.environ.get(DISABLED_EXTENSION_POINTS_ENV, "")
    names.update(item for item in raw.replace(",", " ").split() if item)
    try:
        value = kernel_setting("XADMIN_DISABLED_EXTENSION_POINTS")
    except Exception:  # noqa: BLE001 Django 未配置时忽略配置项读取异常
        value = None
    if isinstance(value, str):
        names.update(item for item in value.replace(",", " ").split() if item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        names.update(str(item).strip() for item in value if str(item).strip())
    return frozenset(names)


def is_point_disabled(point_id: Any) -> bool:
    """扩展点是否被应急旁路禁用（每次调用懒读配置，旁路即时生效为有意特性）。"""
    return isinstance(point_id, str) and point_id in disabled_extension_points()


class ExtensionHub:
    """扩展点与能力的统一调用门面（默认绑定进程级扩展点注册表）。"""

    def __init__(self, registry: ExtensionPointRegistry | None = None, sandbox_manager: Any = _UNSET) -> None:
        self._registry = registry if registry is not None else get_extension_registry()
        self._sandbox_manager = sandbox_manager

    @property
    def registry(self) -> ExtensionPointRegistry:
        """门面绑定的扩展点注册表。"""
        return self._registry

    def _get_sandbox_manager(self) -> Any:
        """懒获取默认沙箱管理器（显式传 ``None`` 表示关闭默认执行器）。"""
        if self._sandbox_manager is _UNSET:
            from common.core.plugin.sandbox import get_sandbox_manager

            return get_sandbox_manager()
        return self._sandbox_manager

    def _execution_for_point(self, point_id: Any) -> Mapping[str, Any] | None:
        """读取扩展点 ``metadata["execution"]`` 声明（缺失返回 ``None``）。"""
        spec = self._registry.get(point_id)
        metadata = getattr(spec, "metadata", None)
        execution = metadata.get("execution") if isinstance(metadata, Mapping) else None
        return execution if isinstance(execution, Mapping) else None

    def _policy_for_point(self, point_id: Any) -> Any:
        """按扩展点 ``metadata["execution"]`` 构造沙箱策略（缺省 5000ms 超时）。"""
        from common.core.plugin.sandbox import SandboxPolicy

        default_policy = SandboxPolicy(timeout_ms=5000)
        execution = self._execution_for_point(point_id)
        if execution is None:
            return default_policy
        policy_mapping: dict[str, Any] = {}
        for raw_key, value in execution.items():
            normalized = str(raw_key).strip().lower()
            if normalized in _EXECUTION_NON_POLICY_KEYS:
                continue
            policy_mapping[_EXECUTION_POLICY_KEYS.get(normalized, raw_key)] = value
        try:
            return SandboxPolicy.from_mapping(policy_mapping)
        except (TypeError, ValueError):
            return default_policy

    def _resolve_executor(self, executor: Callable[..., Any] | None, point_id: Any) -> Callable[..., Any] | None:
        """优先使用调用方给出的执行器；否则按点执行声明解析（``inline`` 直连，缺省走沙箱）。"""
        if executor is not None:
            return executor
        execution = self._execution_for_point(point_id)
        if execution is not None and str(execution.get("executor", "hub")).strip().lower() == "inline":
            return None
        manager = self._get_sandbox_manager()
        if manager is None:
            return None
        # 无 execution 声明的点沿用管理器默认策略（含其熔断阈值），避免默认策略覆盖管理器配置。
        policy = self._policy_for_point(point_id) if execution is not None else None

        def sandbox_executor(
            provider: Callable[..., Any],
            *args: Any,
            contribution_id: str = "",
            **kwargs: Any,
        ) -> Any:
            key = _execution_key(point_id, contribution_id)
            result = manager.execute(key, provider, *args, policy=policy, **kwargs)
            elapsed_ms = getattr(result, "elapsed_ms", 0.0) or 0.0
            if elapsed_ms >= _SLOW_CALL_WARN_MS:
                logger.warning(
                    "扩展点慢调用：point=%s contribution=%s elapsed_ms=%s",
                    point_id,
                    contribution_id or "-",
                    elapsed_ms,
                )
            if not result.ok:
                raise RuntimeError(result.error or "sandbox execution failed")
            return result.value

        return sandbox_executor

    def call(
        self,
        point_id: Any,
        *args: Any,
        context: Any = None,
        executor: Callable[..., Any] | None = None,
        fail_fast: bool = False,
        **kwargs: Any,
    ) -> ExtensionCallReport:
        """调用扩展点全部贡献（默认故障隔离；``context`` / ``executor`` 透传至提供方）。"""
        if is_point_disabled(point_id):
            return ExtensionCallReport(str(point_id), (), (), False, 0)
        return self._registry.call(
            point_id,
            *args,
            context=context,
            executor=self._resolve_executor(executor, point_id),
            fail_fast=fail_fast,
            **kwargs,
        )

    def call_first(
        self,
        point_id: Any,
        *args: Any,
        default: Any = None,
        context: Any = None,
        executor: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        """返回首个非 ``None`` 结果；全部无结果返回 ``default``。"""
        if is_point_disabled(point_id):
            return default
        return self._registry.call_first(
            point_id,
            *args,
            default=default,
            context=context,
            executor=self._resolve_executor(executor, point_id),
            **kwargs,
        )

    def call_contribution(
        self,
        point_id: Any,
        contribution_id: Any,
        *args: Any,
        context: Any = None,
        executor: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        """调用单个贡献（未登记返回 ``None``）；``context`` / ``executor`` 与 ``call`` 同口径。

        用于按贡献定向投递的场景（如插件通知渠道按 code 只调用对应渠道 provider）；
        异常不在此隔离，由调用方按渠道 / 场景决定隔离策略。
        """
        if is_point_disabled(point_id):
            return None
        contribution = self._registry.get(point_id, contribution_id)
        if not isinstance(contribution, ExtensionContribution):
            return None
        call_kwargs = dict(kwargs)
        provider = contribution.provider
        if context is not None and "context" not in call_kwargs and _accepts_context(provider):
            call_kwargs["context"] = context
        resolved_executor = self._resolve_executor(executor, point_id)
        if resolved_executor is not None:
            if "contribution_id" not in call_kwargs and _accepts_contribution_id(resolved_executor):
                call_kwargs["contribution_id"] = contribution.contribution_id
            return resolved_executor(provider, *args, **call_kwargs)
        return provider(*args, **call_kwargs)

    def chain(
        self,
        point_id: Any,
        initial: Any,
        *args: Any,
        context: Any = None,
        executor: Callable[..., Any] | None = None,
        **kwargs: Any,
    ) -> tuple[Any, ExtensionCallReport]:
        """值依次经各贡献转换，返回 ``(最终值, 报告)``。"""
        if is_point_disabled(point_id):
            return initial, ExtensionCallReport(str(point_id))
        return self._registry.chain(
            point_id,
            initial,
            *args,
            context=context,
            executor=self._resolve_executor(executor, point_id),
            **kwargs,
        )

    def register(
        self,
        point_id: Any,
        contribution_id: Any,
        provider: Callable[..., Any],
        *,
        priority: int = 0,
        version: str = "1",
        package: str = "",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> ExtensionContribution:
        """向扩展点登记贡献（重复登记未显式 ``replace=True`` 即 fail-fast）。

        ``replace=True`` 替换既有贡献时同步清理旧版本的执行状态（熔断 / 统计 / 并发桶），
        避免旧版本熔断打开影响新版本调用。
        """
        contribution = self._registry.register(
            point_id,
            contribution_id,
            provider,
            version=version,
            priority=priority,
            package=package,
            metadata=metadata,
            replace=replace,
        )
        if replace:
            self._discard_execution_state(point_id, contribution_id)
        return contribution

    def _discard_execution_state(self, point_id: Any, contribution_id: Any) -> bool:
        """清理单个贡献的沙箱执行状态（管理器未实现 ``discard`` 时静默跳过）。"""
        manager = self._get_sandbox_manager()
        if manager is None:
            return False
        discard = getattr(manager, "discard", None)
        if not callable(discard):
            return False
        key = _execution_key(point_id, contribution_id)
        try:
            discard(key, prefix=False)
        except TypeError:  # 兼容仅接受单个键参数的旧式 / 测试管理器
            discard(key)
        return True

    def unregister(self, point_id: Any, contribution_id: Any) -> bool:
        """移除扩展点贡献并清理其执行状态（幂等；不存在返回 ``False``）。"""
        removed = self._registry.unregister(point_id, contribution_id)
        if removed:
            self._discard_execution_state(point_id, contribution_id)
        return removed

    def provide_capability(
        self,
        name: str,
        provider: Any,
        *,
        version: str = "1",
        package: str = "",
        replace: bool = False,
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        """登记统一能力（转调 ``common.core.capability``），返回 ``provider``。"""
        return _register_capability(
            name,
            provider,
            version=version,
            package=package,
            replace=replace,
            metadata=metadata,
        )

    def get_capability(self, name: str, default: Any = None) -> Any:
        """按名取统一能力提供方；未登记返回 ``default``。"""
        return _get_capability(name, default=default)

    def describe(self, point_id: Any = None) -> dict[str, Any]:
        """扩展点描述（不传 ``point_id`` 时返回全部点的摘要）。"""
        return self._registry.describe(point_id)


_HUB_LOCK = threading.RLock()
_DEFAULT_HUB: ExtensionHub | None = None


def get_extension_hub() -> ExtensionHub:
    """获取进程级默认扩展门面（线程安全懒创建，不加载业务模型）。"""
    global _DEFAULT_HUB
    with _HUB_LOCK:
        if _DEFAULT_HUB is None:
            _DEFAULT_HUB = ExtensionHub()
        return _DEFAULT_HUB


def discard_extension_execution_state(point_id: Any, contribution_id: Any = "") -> bool:
    """清理扩展贡献的沙箱执行状态（熔断 / 统计 / 并发桶；幂等，无默认管理器返回 ``False``）。"""
    return get_extension_hub()._discard_execution_state(point_id, contribution_id)  # noqa: SLF001 复用门面清理路径
