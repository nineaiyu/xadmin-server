#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件上下文（``PluginContext``）：受限注册面与自动撤销作用域.

每个插件实例持有一个独立上下文：

- **本地依赖注入容器**：``provide_service`` / ``resolve_service`` 操作插件本地
  :class:`ServiceContainer`，``resolve_service`` 可回退到宿主容器；清理时
  ``container.clear()`` 统一释放，不污染全局容器；
- **受控注册面**：扩展点贡献、事件订阅、能力、生命周期钩子、runtime 路由与菜单贡献等注册均进入
  ``security_scope(self.security_context)`` 后校验对应权限（不足抛 ``PluginPermissionError`` /
  ``XADM-PKG-410``），同时登记逆序撤销回调；
- **安全执行**：``execute`` / ``execute_remote`` 在权限作用域内按插件
  ``SandboxPolicy`` 经 ``SandboxManager`` 执行，异常 / 超时 / 熔断转为
  ``SandboxResult``；
- **幂等清理**：``cleanup`` 逆序执行撤销回调（异常隔离并记录），最后释放本地
  容器；可重复调用，且外部提前撤销注册不会报错。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, cast

from common.core.capability import (
    get_capability_record,
    register_capability,
    unregister_capability,
)
from common.core.events import emit_event as emit_domain_event
from common.core.events import register_event_handler, unregister_event_handler
from common.core.package.i18n import PackageTranslator
from common.core.package.models import PackageManifest
from common.core.plugin import point_security
from common.core.plugin.container import ServiceContainer, ServiceNotRegisteredError
from common.core.plugin.extension_points import ExtensionPointRegistry, ExtensionPointSpec, get_extension_registry
from common.core.plugin.permissions import (
    CAPABILITY_REGISTER,
    EVENT_PUBLISH,
    EVENT_SUBSCRIBE,
    EXTENSION_REGISTER,
    SANDBOX_SPAWN,
    SERVICE_REGISTER,
    PermissionPolicy,
    PluginSecurityContext,
    require_permission,
    security_scope,
)
from common.core.plugin.routes import (
    RouteRecord,
    register_context_menu,
    register_context_menu_provider,
    register_context_route,
)
from common.core.plugin.sandbox import SandboxManager, SandboxPolicy, SandboxResult
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT, restore_standard_point
from common.core.plugin.storage import StorageContextMixin
from common.utils import get_logger

logger = get_logger(__name__)

_MISSING: Any = object()
_UNDO = Callable[[], Any]


def sandbox_policy_from_manifest(manifest: Any) -> SandboxPolicy:
    """把清单 ``sandbox`` 声明转换为 :class:`SandboxPolicy`（缺省回落默认策略）。"""
    declaration = getattr(manifest, "sandbox", None)
    if declaration is None:
        return SandboxPolicy()
    if isinstance(declaration, SandboxPolicy):
        return declaration
    if isinstance(declaration, Mapping):
        return SandboxPolicy.from_mapping(declaration)
    to_dict = getattr(declaration, "to_dict", None)
    if callable(to_dict):
        return SandboxPolicy.from_mapping(dict(to_dict()))
    fields = (
        "mode",
        "timeout_ms",
        "max_concurrency",
        "circuit_breaker_threshold",
        "reset_ms",
        "memory_mb",
        "cpu_seconds",
    )
    kwargs = {name: getattr(declaration, name) for name in fields if hasattr(declaration, name)}
    return SandboxPolicy(**kwargs) if kwargs else SandboxPolicy()


class PluginContext(StorageContextMixin):
    """单个插件的运行时上下文（本地容器 + 权限作用域 + 自动撤销 + 数据存储）。"""

    def __init__(
        self,
        manifest: PackageManifest,
        *,
        security_context: PluginSecurityContext | None = None,
        sandbox_policy: SandboxPolicy | None = None,
        container: ServiceContainer | None = None,
        host_container: ServiceContainer | None = None,
        extensions: ExtensionPointRegistry | None = None,
        sandbox_manager: SandboxManager | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self.manifest = manifest
        self.package_id: str = str(getattr(manifest, "id", "") or "")
        self.version: str = str(getattr(manifest, "version", "") or "")
        self.security_context = security_context or PermissionPolicy().resolve(manifest)
        self.sandbox_policy = sandbox_policy or sandbox_policy_from_manifest(manifest)
        self.container = container or ServiceContainer()
        self.host_container = host_container
        self.extensions = extensions or get_extension_registry()
        self._owns_sandbox = sandbox_manager is None
        self.sandbox_manager = sandbox_manager or SandboxManager(self.sandbox_policy)
        self.metadata: dict[str, Any] = dict(metadata or {})
        self._lock = threading.RLock()
        self._translator: PackageTranslator | None = None
        self._undo: list[_UNDO] = []
        self._lifecycle_hook_seq = 0
        self._menu_seq = 0
        self._registered: dict[str, int] = {
            "services": 0,
            "extensions": 0,
            "extension_points": 0,
            "events": 0,
            "capabilities": 0,
            "lifecycle_hooks": 0,
            "routes": 0,
        }

    @property
    def root(self) -> Path:
        """插件根目录（来自清单 ``root``）。"""
        value = getattr(self.manifest, "root", None)
        return Path(value) if value else Path()

    @property
    def registered(self) -> dict[str, int]:
        """当前上下文累计成功登记计数快照。"""
        with self._lock:
            return dict(self._registered)

    def translate(self, key: str, default: str | None = None, language: str | None = None) -> str:
        """翻译包内词条（插件根 ``locales/<lang>.json``；回退规则见 ``common.core.package.i18n``，只读无需权限）。"""
        if not getattr(self.manifest, "root", None):
            return default if default is not None else key
        with self._lock:
            translator = self._translator = self._translator or PackageTranslator(self.root)
        return translator.translate(key, default=default, language=language)

    @contextmanager
    def _permission(self, permission: str) -> Iterator[None]:
        with security_scope(self.security_context):
            require_permission(permission)
            yield

    def _count(self, kind: str) -> None:
        with self._lock:
            self._registered[kind] = self._registered.get(kind, 0) + 1

    def _record_undo(self, undo: _UNDO) -> None:
        with self._lock:
            self._undo.append(undo)

    def provide_service(
        self,
        token: Any,
        factory: Callable[..., Any],
        *,
        lifetime: Any = "singleton",
        dependencies: Any = None,
        dispose: Callable[[Any], None] | None = None,
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> None:
        """在插件本地容器注册服务（权限 ``service.register``）。"""
        with self._permission(SERVICE_REGISTER):
            self.container.register(
                token,
                factory,
                lifetime=lifetime,
                dependencies=dependencies,
                dispose=dispose,
                metadata=metadata,
                replace=replace,
            )
        self._count("services")

    def resolve_service(self, token: Any, default: Any = _MISSING) -> Any:
        """解析服务：先本地容器，再宿主容器；均无时按 ``default`` 语义处理。"""
        if self.container.has(token):
            return self.container.resolve(token)
        if self.host_container is not None and self.host_container.is_plugin_accessible(token):
            return self.host_container.resolve(token)
        if default is not _MISSING:
            return default
        raise ServiceNotRegisteredError(token)

    def scope(self) -> Any:
        """创建本地容器作用域（退出自动释放 scoped 实例）。"""
        return self.container.create_scope()

    def register_extension(
        self,
        point_id: str,
        contribution_id: str,
        provider: Callable[..., Any],
        *,
        priority: int = 0,
        version: str = "1",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> Any:
        """登记扩展点贡献（权限 ``extension.register``），清理时自动撤销。"""
        with self._permission(EXTENSION_REGISTER):
            point_security.ensure_point_registration_allowed(self.security_context, point_id, self.extensions)
            contribution = self.extensions.register(
                point_id,
                contribution_id,
                provider,
                priority=priority,
                version=version,
                package=self.package_id,
                metadata=metadata,
                replace=replace,
            )
        self._record_undo(
            lambda: point_security.unregister_extension_contribution(
                self.extensions, point_id, contribution_id, sandbox_manager=self.sandbox_manager
            )
        )
        self._count("extensions")
        return contribution

    def define_extension_point(
        self,
        point_id: str,
        *,
        version: str = "1",
        category: str = "",
        description: str = "",
        error_policy: str = "isolate",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> Any:
        """定义扩展点（权限 ``extension.register``）；清理时移除或恢复原定义。"""
        with self._permission(EXTENSION_REGISTER):
            existing = cast(ExtensionPointSpec | None, self.extensions.get(point_id))
            point_security.ensure_point_definition_allowed(point_id, metadata, existing)
            spec = self.extensions.define(
                point_id,
                version=version,
                category=category,
                description=description,
                error_policy=error_policy,
                metadata=metadata,
                replace=replace,
            )
        if existing is None:
            self._record_undo(lambda: self._drop_defined_point(point_id))
        else:
            snapshot = point_security.snapshot_point_spec(existing)
            self._record_undo(lambda: point_security.restore_point_spec(self.extensions, snapshot))
        self._count("extension_points")
        return spec

    def _drop_defined_point(self, point_id: str) -> None:
        """清理本上下文新建的扩展点（经注册表正式移除 API；点已不存在时幂等）。"""
        self.extensions.remove_point(point_id, remove_contributions=True, allow_standard=True)

    def on_event(self, event_name: str, handler: Callable[..., Any], *, priority: int = 0) -> Callable[..., Any]:
        """订阅领域事件（权限 ``event.subscribe``），清理时自动撤销。"""
        with self._permission(EVENT_SUBSCRIBE):
            registered = register_event_handler(event_name, handler, priority=priority)
        self._record_undo(lambda: unregister_event_handler(event_name, handler))
        self._count("events")
        return registered

    def provide_capability(
        self,
        name: str,
        provider: Any,
        *,
        version: str = "1",
        replace: bool = False,
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        """登记能力（权限 ``capability.register``），清理时撤销或恢复被覆盖的旧能力。"""
        with self._permission(CAPABILITY_REGISTER):
            previous = get_capability_record(name)
            result = register_capability(
                name,
                provider,
                version=version,
                package=self.package_id,
                replace=replace,
                metadata=metadata,
            )
        if previous is None:
            self._record_undo(lambda: unregister_capability(name))
        else:
            self._record_undo(
                lambda: register_capability(
                    name,
                    previous.provider,
                    version=previous.version,
                    package=previous.package,
                    replace=True,
                    metadata=previous.metadata,
                )
            )
        self._count("capabilities")
        return result

    def emit_event(self, name: str, payload: Any = None, *, version: str = "1") -> int:
        """广播领域事件（权限 ``event.publish``）；事件载荷在宿主上下文分发。"""
        with self._permission(EVENT_PUBLISH):
            pass
        return emit_domain_event(name, payload, version=version, source=self.package_id)

    def register_lifecycle_hook(
        self,
        handler: Callable[..., Any],
        *,
        contribution_id: str | None = None,
        priority: int = 0,
    ) -> str:
        """在 ``core.lifecycle.hook`` 登记生命周期钩子（权限 ``extension.register``），返回贡献 id。"""
        with self._permission(EXTENSION_REGISTER):
            restore_standard_point(self.extensions, LIFECYCLE_HOOK_POINT)
            cid = contribution_id if contribution_id is not None else self._next_lifecycle_id()
            self.extensions.register(
                LIFECYCLE_HOOK_POINT,
                cid,
                handler,
                priority=priority,
                package=self.package_id,
            )
        self._record_undo(
            lambda: point_security.unregister_extension_contribution(
                self.extensions, LIFECYCLE_HOOK_POINT, cid, sandbox_manager=self.sandbox_manager
            )
        )
        self._count("lifecycle_hooks")
        return cid

    def _next_lifecycle_id(self) -> str:
        base = f"{self.package_id}.lifecycle"
        with self._lock:
            seq = self._lifecycle_hook_seq
            while True:
                candidate = base if seq == 0 else f"{base}.{seq}"
                if self.extensions.get(LIFECYCLE_HOOK_POINT, candidate) is None:
                    self._lifecycle_hook_seq = seq + 1
                    return candidate
                seq += 1

    def register_route(
        self,
        pattern: str,
        handler: Callable[..., Any],
        *,
        methods: Sequence[str] | None = None,
        name: str = "",
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> RouteRecord:
        """登记进程内 runtime 路由（权限 ``route.register``），清理时自动撤销。"""
        return register_context_route(self, pattern, handler, methods, name, metadata, replace)

    def register_menu(
        self,
        menu_or_menus: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        *,
        contribution_id: str | None = None,
        priority: int = 0,
        replace: bool = False,
    ) -> str:
        """登记静态菜单节点贡献到 ``core.menu.provider``（权限 ``extension.register``），返回贡献 id。"""
        return register_context_menu(self, menu_or_menus, contribution_id, priority, replace)

    def register_menu_provider(
        self,
        provider: Callable[..., Any],
        *,
        contribution_id: str | None = None,
        priority: int = 0,
        replace: bool = False,
    ) -> str:
        """登记动态菜单提供方到 ``core.menu.provider``（权限 ``extension.register``），返回贡献 id。"""
        return register_context_menu_provider(self, provider, contribution_id, priority, replace)

    def execute(
        self,
        fn: Callable[..., Any],
        *args: Any,
        fallback: Any = _MISSING,
        key: str = "",
        **kwargs: Any,
    ) -> SandboxResult:
        """在权限作用域内按插件沙箱策略执行 ``fn``（不抛异常，统一返回结果）。"""
        context = self.security_context

        def runner() -> Any:
            with security_scope(context):
                return fn(*args, **kwargs)

        call_kwargs: dict[str, Any] = {"policy": self.sandbox_policy}
        if fallback is not _MISSING:
            call_kwargs["fallback"] = fallback
        with security_scope(context):
            return self.sandbox_manager.execute(key or self.package_id, runner, **call_kwargs)

    def execute_remote(
        self,
        target: str,
        payload: Any = None,
        fallback: Any = _MISSING,
        key: str = "",
        extra_env: Mapping[str, str] | None = None,
        *,
        args: Sequence[Any] | None = None,
        kwargs: Mapping[str, Any] | None = None,
    ) -> SandboxResult:
        """在子进程沙箱执行外部目标 ``module:function``（权限 ``sandbox.spawn``，支持 args/kwargs）。"""
        with self._permission(SANDBOX_SPAWN):
            call_kwargs: dict[str, Any] = {
                "policy": self.sandbox_policy,
                "extra_env": extra_env,
                "args": args,
                "kwargs": kwargs,
            }
            if fallback is not _MISSING:
                call_kwargs["fallback"] = fallback
            return self.sandbox_manager.execute_subprocess(
                key or self.package_id,
                target,
                payload,
                **call_kwargs,
            )

    def cleanup(self) -> list[str]:
        """逆序执行撤销回调并清空本地容器（幂等；返回隔离掉的错误描述列表）。"""
        with self._lock:
            callbacks = list(reversed(self._undo))
            self._undo.clear()
        errors: list[str] = []
        for callback in callbacks:
            try:
                callback()
            except BaseException as exc:  # noqa: BLE001 撤销回调故障隔离：单个撤销失败不阻断其余清理
                logger.exception("插件 %s 撤销回调失败：%r", self.package_id, callback)
                errors.append(f"{type(exc).__name__}: {exc}")
        try:
            self.container.clear()
        except BaseException as exc:  # noqa: BLE001 容器释放故障隔离：清理必须继续并记录错误
            logger.exception("插件 %s 释放本地容器失败", self.package_id)
            errors.append(f"container.clear: {type(exc).__name__}: {exc}")
        if self._owns_sandbox:
            try:
                self.sandbox_manager.shutdown(wait=False)
            except BaseException as exc:  # noqa: BLE001 沙箱关闭故障隔离：不阻断清理
                logger.exception("插件 %s 关闭本地沙箱失败", self.package_id)
                errors.append(f"sandbox.shutdown: {type(exc).__name__}: {exc}")
        return errors

    def __enter__(self) -> PluginContext:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> Literal[False]:
        self.cleanup()
        return False


def create_plugin_context(
    manifest: PackageManifest,
    *,
    host_container: ServiceContainer | None = None,
    policy: PermissionPolicy | None = None,
    registry: ExtensionPointRegistry | None = None,
    sandbox_manager: SandboxManager | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> PluginContext:
    """按清单与宿主策略创建插件上下文（权限快照、沙箱策略、默认注册表）。"""
    permission_policy = policy or PermissionPolicy()
    security_context = permission_policy.resolve(manifest)
    sandbox_policy = sandbox_policy_from_manifest(manifest)
    return PluginContext(
        manifest,
        security_context=security_context,
        sandbox_policy=sandbox_policy,
        host_container=host_container,
        extensions=registry or get_extension_registry(),
        sandbox_manager=sandbox_manager,
        metadata=metadata,
    )
