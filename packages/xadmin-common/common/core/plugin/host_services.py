#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""宿主可注入服务（DI 接线）与 ``PluginContext.resolve_service`` 宿主回退实现.

宿主管理器在进程级 / 应用级容器登记首批安全且真实有用的宿主服务（均标记
``metadata.plugin_accessible=True``，并在解析时校验 ``metadata.required_permission``）：

- ``HOST_EVENT_PUBLISHER_TOKEN``：向指定事件发布领域事件（内部走 ``emit_event``，
  需 ``event.publish``）；
- ``HOST_SETTINGS_READER_TOKEN``：按本包清单 ``backend.settingsSchema`` 读取生效配置值
  （复用 :func:`common.core.package.get_package_setting`，需 ``settings.read``）；
- ``HOST_REQUEST_SERVICE_TOKEN``：读取当前请求 / 用户 / 请求 id（复用
  :func:`common.local.get_current_request`，需 ``data.read``）。

若要把服务保持为内部使用，宿主容器服务只需不标记 ``plugin_accessible=True`` 即可对插件隐藏。
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from common.core.package.issue_codes import CODE_SERVICE_RESOLUTION
from common.core.plugin.container import (
    ServiceContainer,
    ServiceLifetime,
    ServiceNotRegisteredError,
    ServiceResolutionError,
)
from common.core.plugin.permissions import (
    DATA_READ,
    EVENT_PUBLISH,
    SETTINGS_READ,
    PluginSecurityContext,
    current_security_context,
    require_permission,
    security_scope,
)
from common.core.plugin.service_errors import _token_label

HOST_EVENT_PUBLISHER_TOKEN = "xadmin.host.event_publisher"
HOST_SETTINGS_READER_TOKEN = "xadmin.host.settings_reader"
HOST_REQUEST_SERVICE_TOKEN = "xadmin.host.request"
HOST_SERVICE_TOKENS: tuple[str, ...] = (
    HOST_EVENT_PUBLISHER_TOKEN,
    HOST_SETTINGS_READER_TOKEN,
    HOST_REQUEST_SERVICE_TOKEN,
)

_ACTIVE_MANIFEST: ContextVar[Any] = ContextVar("xadmin_host_service_manifest", default=None)
_MISSING: Any = object()


@contextmanager
def host_service_scope(manifest: Any) -> Iterator[None]:
    """在宿主服务解析期间绑定当前插件清单（配置读取服务按包隔离）。"""

    token = _ACTIVE_MANIFEST.set(manifest)
    try:
        yield
    finally:
        _ACTIVE_MANIFEST.reset(token)


def current_host_service_manifest() -> Any:
    return _ACTIVE_MANIFEST.get()


def _require(context: PluginSecurityContext | None, permission: str) -> None:
    if context is not None:
        context.require(permission)
    else:
        require_permission(permission)


class HostEventPublisher:
    """宿主事件发布服务（受插件 ``event.publish`` 权限约束）。"""

    def __init__(self, emitter: Any = None, *, security_context: PluginSecurityContext | None = None) -> None:
        self._emitter = emitter
        self._security_context = security_context

    def publish(self, name: str, payload: Any = None, *, version: str = "1") -> int:
        _require(self._security_context, EVENT_PUBLISH)
        if self._emitter is not None:
            return int(self._emitter(name, payload, version=version) or 0)
        from common.core.events import emit_event

        context = self._security_context or current_security_context()
        source = context.package_id if context is not None else "xadmin"
        return int(emit_event(name, payload, version=version, source=source) or 0)


class HostSettingsReader:
    """按本包 ``settingsSchema`` 读取生效配置值（受插件 ``settings.read`` 约束）。"""

    def __init__(
        self,
        manifest: Any,
        *,
        config: Any = None,
        security_context: PluginSecurityContext | None = None,
    ) -> None:
        self._manifest = manifest
        self._config = config
        self._security_context = security_context
        self._schema: Any = None
        self._lock = threading.RLock()

    def _load_schema(self) -> Any:
        if self._schema is None:
            from common.core.package import load_package_settings_schema

            with self._lock:
                if self._schema is None:
                    self._schema = load_package_settings_schema(self._manifest)
        return self._schema

    def get(self, key: str, default: Any = None, *, mask_secret: bool = False) -> Any:
        _require(self._security_context, SETTINGS_READ)
        from common.core.package import get_package_setting

        schema = self._load_schema()
        try:
            return get_package_setting(schema, key, config=self._config, mask_secret=mask_secret)
        except KeyError:
            return default


class HostRequestService:
    """当前请求 / 用户 / 请求 id 只读服务（受插件 ``data.read`` 约束）。"""

    def __init__(self, *, security_context: PluginSecurityContext | None = None) -> None:
        self._security_context = security_context

    def current_request(self) -> Any:
        _require(self._security_context, DATA_READ)
        from common.local import get_current_request

        return get_current_request()

    def current_user(self) -> Any:
        request = self.current_request()
        return getattr(request, "user", None) if request is not None else None

    def request_id(self) -> str:
        request = self.current_request()
        if request is None:
            return ""
        return str(getattr(request, "request_uuid", "") or "")


def _create_settings_reader() -> HostSettingsReader:
    manifest = current_host_service_manifest()
    if manifest is None:
        raise ServiceResolutionError(
            f"宿主配置读取服务缺少插件清单上下文（宿主服务解析须经 PluginContext.resolve_service；{CODE_SERVICE_RESOLUTION}）"
        )
    return HostSettingsReader(manifest, security_context=current_security_context())


def _create_event_publisher() -> HostEventPublisher:
    return HostEventPublisher(security_context=current_security_context())


def _create_request_service() -> HostRequestService:
    return HostRequestService(security_context=current_security_context())


def register_host_services(container: ServiceContainer) -> ServiceContainer:
    """向宿主容器登记首批可访问宿主服务（幂等；返回同一容器便于链式接线）。"""

    if not container.has(HOST_EVENT_PUBLISHER_TOKEN):
        container.register(
            HOST_EVENT_PUBLISHER_TOKEN,
            _create_event_publisher,
            lifetime=ServiceLifetime.TRANSIENT,
            metadata={"plugin_accessible": True, "required_permission": EVENT_PUBLISH},
        )
    if not container.has(HOST_SETTINGS_READER_TOKEN):
        container.register(
            HOST_SETTINGS_READER_TOKEN,
            _create_settings_reader,
            lifetime=ServiceLifetime.TRANSIENT,
            metadata={"plugin_accessible": True, "required_permission": SETTINGS_READ},
        )
    if not container.has(HOST_REQUEST_SERVICE_TOKEN):
        container.register(
            HOST_REQUEST_SERVICE_TOKEN,
            _create_request_service,
            lifetime=ServiceLifetime.TRANSIENT,
            metadata={"plugin_accessible": True, "required_permission": DATA_READ},
        )
    return container


def _available_host_services(container: ServiceContainer) -> str:
    tokens = container.plugin_accessible_tokens()
    if not tokens:
        return "当前宿主未提供服务 token（no host service tokens）"
    return (
        "可用宿主服务 token："
        + ", ".join(_token_label(token) for token in tokens)
        + "（available host service tokens）"
    )


def host_service_not_registered(container: ServiceContainer, token: Any) -> ServiceNotRegisteredError:
    """构造带可用宿主服务列表的未注册错误（便于插件作者定位）。"""

    listing = _available_host_services(container)
    if container.has(token):
        hint = (
            f"服务存在于宿主容器但未标记 plugin_accessible=True，不可被插件解析"
            f"（host service not plugin_accessible）；{listing}"
        )
    else:
        hint = listing
    return ServiceNotRegisteredError(token, hint=hint)


class HostServiceContextMixin:
    """``PluginContext.resolve_service`` 实现（本地容器优先，宿主容器按权限与白名单回退）。"""

    container: ServiceContainer
    host_container: ServiceContainer | None
    security_context: PluginSecurityContext
    manifest: Any
    package_id: str

    def resolve_service(self, token: Any, default: Any = _MISSING) -> Any:
        if self.container.has(token):
            return self.container.resolve(token)
        host = self.host_container
        if host is not None:
            if host.is_plugin_accessible(token):
                metadata: Mapping[str, Any] = host.plugin_service_metadata(token) or {}
                required = metadata.get("required_permission")
                if isinstance(required, str) and required:
                    with security_scope(self.security_context):
                        require_permission(required)
                with security_scope(self.security_context), host_service_scope(self.manifest):
                    return host.resolve(token)
            if default is not _MISSING:
                return default
            raise host_service_not_registered(host, token)
        if default is not _MISSING:
            return default
        raise ServiceNotRegisteredError(
            token,
            hint="当前宿主未提供服务 token（no host service tokens）",
        )
