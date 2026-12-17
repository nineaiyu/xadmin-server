#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一扩展门面（ExtensionHub）.

业务消费点与插件注册面统一经本门面访问扩展点注册表与能力注册表：

- 扩展点调用（``call`` / ``call_first`` / ``chain``）统一透传 ``context`` 与 ``executor``
  （沙箱执行器），异常隔离语义与注册表一致；
- 注册 / 卸载、能力登记 / 查询收敛到同一入口，便于测试注入自定义注册表；
- ``get_extension_hub()`` 提供线程安全的进程级单例（懒创建，导入期不加载业务模型）。
"""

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
    get_extension_registry,
)

#: 沙箱执行器默认使用的熔断 / 统计键
_SANDBOX_KEY = "extension.hub"


class ExtensionHub:
    """扩展点与能力的统一调用门面（默认绑定进程级扩展点注册表）。"""

    def __init__(self, registry: ExtensionPointRegistry | None = None, sandbox_manager: Any = None) -> None:
        self._registry = registry if registry is not None else get_extension_registry()
        self._sandbox_manager = sandbox_manager

    @property
    def registry(self) -> ExtensionPointRegistry:
        """门面绑定的扩展点注册表。"""
        return self._registry

    def _resolve_executor(self, executor: Callable[..., Any] | None) -> Callable[..., Any] | None:
        """优先使用调用方给出的执行器；否则在配置了沙箱管理器时构造轻量沙箱执行器。"""
        if executor is not None or self._sandbox_manager is None:
            return executor
        manager = self._sandbox_manager

        def sandbox_executor(provider: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
            result = manager.execute(_SANDBOX_KEY, provider, *args, **kwargs)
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
        return self._registry.call(
            point_id,
            *args,
            context=context,
            executor=self._resolve_executor(executor),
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
        return self._registry.call_first(
            point_id,
            *args,
            default=default,
            context=context,
            executor=self._resolve_executor(executor),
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
        contribution = self._registry.get(point_id, contribution_id)
        if not isinstance(contribution, ExtensionContribution):
            return None
        call_kwargs = dict(kwargs)
        provider = contribution.provider
        if context is not None and "context" not in call_kwargs and _accepts_context(provider):
            call_kwargs["context"] = context
        resolved_executor = self._resolve_executor(executor)
        if resolved_executor is not None:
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
        return self._registry.chain(
            point_id,
            initial,
            *args,
            context=context,
            executor=self._resolve_executor(executor),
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
        """向扩展点登记贡献（重复登记未显式 ``replace=True`` 即 fail-fast）。"""
        return self._registry.register(
            point_id,
            contribution_id,
            provider,
            version=version,
            priority=priority,
            package=package,
            metadata=metadata,
            replace=replace,
        )

    def unregister(self, point_id: Any, contribution_id: Any) -> bool:
        """移除扩展点贡献（幂等；不存在返回 ``False``）。"""
        return self._registry.unregister(point_id, contribution_id)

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
