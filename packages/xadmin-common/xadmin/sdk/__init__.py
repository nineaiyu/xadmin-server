# -*- coding: utf-8 -*-
"""二开插件后端稳定 SDK（``xadmin.sdk``）。

本模块是 ``common.plugin_sdk`` 的稳定命名空间门面：

1. **对象恒等**：每个导出名都指向 ``common.plugin_sdk`` 的同一对象（再导出，不复制实现），
   打补丁 / 注入 / 类型判定不会因门面而错位；
2. **按需解析**：模块级只声明导出清单与 ``__getattr__``，首次访问时才解析提供方——
   避免仅 ``import xadmin.sdk`` 就提前加载 Django 模型与业务域符号；
3. **稳定面只增不删**：新增能力先进入 ``common.plugin_sdk``，本模块清单同步收录；
   废弃遵循 ``common.plugin_sdk`` 的稳定性契约（至少两个小版本过渡期）；
4. **测试夹具迁出**：9 个进程级 ``reset_*`` 钩子的正式位置是 ``xadmin.testing``；
   本模块保留同名兼容导出，调用时发 ``DeprecationWarning``（请改从 ``xadmin.testing`` 导入）。

典型用法::

    from xadmin.sdk import BaseModelSet, BaseModelSerializer, DbAuditModel
    from xadmin.sdk import ServiceContainer, register_extension, SandboxPolicy
    from xadmin.sdk import PluginRuntimeManager, PluginContext, require_permission

类型检查由同目录上层的 ``py.typed`` 标记开启（PEP 561）。
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from common.core.capability import reset_capabilities as reset_capabilities
    from common.core.events import reset_event_handlers as reset_event_handlers
    from common.core.plugin.container import reset_container as reset_container
    from common.core.plugin.extension_points import reset_extension_points as reset_extension_points
    from common.core.plugin.lifecycle import reset_plugin_manager as reset_plugin_manager
    from common.core.plugin.permissions import reset_permission_audit_hooks as reset_permission_audit_hooks
    from common.core.plugin.routes import reset_runtime_routes as reset_runtime_routes
    from common.core.plugin.sandbox import reset_sandbox_manager as reset_sandbox_manager
    from common.core.plugin.storage import reset_storage_backend as reset_storage_backend
    from common.plugin_sdk import AI_ACTION_POINT as AI_ACTION_POINT
    from common.plugin_sdk import APPROVAL_BIZ_RENDERER_POINT as APPROVAL_BIZ_RENDERER_POINT
    from common.plugin_sdk import AUTH_POLICY_POINT as AUTH_POLICY_POINT
    from common.plugin_sdk import CAPABILITY_REGISTER as CAPABILITY_REGISTER
    from common.plugin_sdk import CORE as CORE
    from common.plugin_sdk import DATA_READ as DATA_READ
    from common.plugin_sdk import DATA_WRITE as DATA_WRITE
    from common.plugin_sdk import EVENT_PUBLISH as EVENT_PUBLISH
    from common.plugin_sdk import EVENT_SUBSCRIBE as EVENT_SUBSCRIBE
    from common.plugin_sdk import EXPORT_FORMATTER_POINT as EXPORT_FORMATTER_POINT
    from common.plugin_sdk import EXTENSION_REGISTER as EXTENSION_REGISTER
    from common.plugin_sdk import FILESYSTEM_READ as FILESYSTEM_READ
    from common.plugin_sdk import FILESYSTEM_WRITE as FILESYSTEM_WRITE
    from common.plugin_sdk import HOST_EVENT_PUBLISHER_TOKEN as HOST_EVENT_PUBLISHER_TOKEN
    from common.plugin_sdk import HOST_REQUEST_SERVICE_TOKEN as HOST_REQUEST_SERVICE_TOKEN
    from common.plugin_sdk import HOST_SERVICE_TOKENS as HOST_SERVICE_TOKENS
    from common.plugin_sdk import HOST_SETTINGS_READER_TOKEN as HOST_SETTINGS_READER_TOKEN
    from common.plugin_sdk import HTTP_INTERCEPTOR_POINT as HTTP_INTERCEPTOR_POINT
    from common.plugin_sdk import LIFECYCLE_EVENT_NAME as LIFECYCLE_EVENT_NAME
    from common.plugin_sdk import LIFECYCLE_HOOK_POINT as LIFECYCLE_HOOK_POINT
    from common.plugin_sdk import LIFECYCLE_MANAGE as LIFECYCLE_MANAGE
    from common.plugin_sdk import MANIFEST_SCHEMA_VERSION as MANIFEST_SCHEMA_VERSION
    from common.plugin_sdk import MENU_PROVIDER_POINT as MENU_PROVIDER_POINT
    from common.plugin_sdk import NETWORK_OUTBOUND as NETWORK_OUTBOUND
    from common.plugin_sdk import NOTIFICATION_CHANNEL_POINT as NOTIFICATION_CHANNEL_POINT
    from common.plugin_sdk import OPTIONAL as OPTIONAL
    from common.plugin_sdk import PLUGIN_MODULE_FILENAME as PLUGIN_MODULE_FILENAME
    from common.plugin_sdk import PLUGIN_SDK_VERSION as PLUGIN_SDK_VERSION
    from common.plugin_sdk import PLUGIN_STATE_TRANSITIONS as PLUGIN_STATE_TRANSITIONS
    from common.plugin_sdk import ROUTE_REGISTER as ROUTE_REGISTER
    from common.plugin_sdk import SANDBOX_SPAWN as SANDBOX_SPAWN
    from common.plugin_sdk import SEARCH_PROVIDER_POINT as SEARCH_PROVIDER_POINT
    from common.plugin_sdk import SERVICE_REGISTER as SERVICE_REGISTER
    from common.plugin_sdk import SETTINGS_READ as SETTINGS_READ
    from common.plugin_sdk import SETTINGS_WRITE as SETTINGS_WRITE
    from common.plugin_sdk import STABLE_EXTENSION_POINTS as STABLE_EXTENSION_POINTS
    from common.plugin_sdk import STANDARD as STANDARD
    from common.plugin_sdk import STANDARD_EXTENSION_POINTS as STANDARD_EXTENSION_POINTS
    from common.plugin_sdk import STAT_KEYS as STAT_KEYS
    from common.plugin_sdk import TRUST_LEVELS as TRUST_LEVELS
    from common.plugin_sdk import WILDCARD as WILDCARD
    from common.plugin_sdk import ApprovalRequired as ApprovalRequired
    from common.plugin_sdk import AsyncJsonWebsocket as AsyncJsonWebsocket
    from common.plugin_sdk import BaseFilterSet as BaseFilterSet
    from common.plugin_sdk import BaseModelSerializer as BaseModelSerializer
    from common.plugin_sdk import BaseModelSet as BaseModelSet
    from common.plugin_sdk import CapabilityRecord as CapabilityRecord
    from common.plugin_sdk import CircuitBreaker as CircuitBreaker
    from common.plugin_sdk import CircularDependencyError as CircularDependencyError
    from common.plugin_sdk import ContractEntry as ContractEntry
    from common.plugin_sdk import ContractProvider as ContractProvider
    from common.plugin_sdk import ContractProviderRecord as ContractProviderRecord
    from common.plugin_sdk import ContractRequirement as ContractRequirement
    from common.plugin_sdk import ContractResolution as ContractResolution
    from common.plugin_sdk import ContractRuntimeError as ContractRuntimeError
    from common.plugin_sdk import ContractRuntimeRegistry as ContractRuntimeRegistry
    from common.plugin_sdk import DbAuditModel as DbAuditModel
    from common.plugin_sdk import DependencyProblem as DependencyProblem
    from common.plugin_sdk import DependencyResolution as DependencyResolution
    from common.plugin_sdk import DomainEvent as DomainEvent
    from common.plugin_sdk import DynamicPageNumber as DynamicPageNumber
    from common.plugin_sdk import EventHandlerRegistration as EventHandlerRegistration
    from common.plugin_sdk import ExtensionCallReport as ExtensionCallReport
    from common.plugin_sdk import ExtensionContribution as ExtensionContribution
    from common.plugin_sdk import ExtensionFailure as ExtensionFailure
    from common.plugin_sdk import ExtensionHub as ExtensionHub
    from common.plugin_sdk import ExtensionPointError as ExtensionPointError
    from common.plugin_sdk import ExtensionPointRegistry as ExtensionPointRegistry
    from common.plugin_sdk import ExtensionPointSpec as ExtensionPointSpec
    from common.plugin_sdk import HostEventPublisher as HostEventPublisher
    from common.plugin_sdk import HostRequestService as HostRequestService
    from common.plugin_sdk import HostSettingsReader as HostSettingsReader
    from common.plugin_sdk import InMemoryStorageBackend as InMemoryStorageBackend
    from common.plugin_sdk import InProcessSandbox as InProcessSandbox
    from common.plugin_sdk import InvalidPermissionError as InvalidPermissionError
    from common.plugin_sdk import InvalidPluginTransitionError as InvalidPluginTransitionError
    from common.plugin_sdk import ModuleSpec as ModuleSpec
    from common.plugin_sdk import PackageManifest as PackageManifest
    from common.plugin_sdk import PackageTranslator as PackageTranslator
    from common.plugin_sdk import PermissionPolicy as PermissionPolicy
    from common.plugin_sdk import PluginContext as PluginContext
    from common.plugin_sdk import PluginDependencyResolver as PluginDependencyResolver
    from common.plugin_sdk import PluginDescriptor as PluginDescriptor
    from common.plugin_sdk import PluginLifecycleError as PluginLifecycleError
    from common.plugin_sdk import PluginLoadError as PluginLoadError
    from common.plugin_sdk import PluginNotFoundError as PluginNotFoundError
    from common.plugin_sdk import PluginPermissionError as PluginPermissionError
    from common.plugin_sdk import PluginRegistrationError as PluginRegistrationError
    from common.plugin_sdk import PluginRuntimeManager as PluginRuntimeManager
    from common.plugin_sdk import PluginSecurityContext as PluginSecurityContext
    from common.plugin_sdk import PluginState as PluginState
    from common.plugin_sdk import PluginStatus as PluginStatus
    from common.plugin_sdk import PluginStorage as PluginStorage
    from common.plugin_sdk import PluginValidationError as PluginValidationError
    from common.plugin_sdk import RouteMatch as RouteMatch
    from common.plugin_sdk import RouteRecord as RouteRecord
    from common.plugin_sdk import RuntimeRouteError as RuntimeRouteError
    from common.plugin_sdk import RuntimeRouteRegistry as RuntimeRouteRegistry
    from common.plugin_sdk import RuntimeRouteTypeError as RuntimeRouteTypeError
    from common.plugin_sdk import SandboxDeclaration as SandboxDeclaration
    from common.plugin_sdk import SandboxError as SandboxError
    from common.plugin_sdk import SandboxManager as SandboxManager
    from common.plugin_sdk import SandboxPolicy as SandboxPolicy
    from common.plugin_sdk import SandboxResult as SandboxResult
    from common.plugin_sdk import SearchColumnsAction as SearchColumnsAction
    from common.plugin_sdk import SearchFieldsAction as SearchFieldsAction
    from common.plugin_sdk import ServiceContainer as ServiceContainer
    from common.plugin_sdk import ServiceDescriptor as ServiceDescriptor
    from common.plugin_sdk import ServiceError as ServiceError
    from common.plugin_sdk import ServiceLifetime as ServiceLifetime
    from common.plugin_sdk import ServiceNotRegisteredError as ServiceNotRegisteredError
    from common.plugin_sdk import ServiceResolutionError as ServiceResolutionError
    from common.plugin_sdk import ServiceScope as ServiceScope
    from common.plugin_sdk import StorageBackend as StorageBackend
    from common.plugin_sdk import StorageContextMixin as StorageContextMixin
    from common.plugin_sdk import SubprocessSandbox as SubprocessSandbox
    from common.plugin_sdk import can_transition as can_transition
    from common.plugin_sdk import capability as capability
    from common.plugin_sdk import create_plugin_context as create_plugin_context
    from common.plugin_sdk import current_security_context as current_security_context
    from common.plugin_sdk import default_contract_provider as default_contract_provider
    from common.plugin_sdk import describe_standard_points as describe_standard_points
    from common.plugin_sdk import emit_event as emit_event
    from common.plugin_sdk import ensure_transition as ensure_transition
    from common.plugin_sdk import get_biz_syncer as get_biz_syncer
    from common.plugin_sdk import get_capability as get_capability
    from common.plugin_sdk import get_capability_record as get_capability_record
    from common.plugin_sdk import get_container as get_container
    from common.plugin_sdk import get_extension_hub as get_extension_hub
    from common.plugin_sdk import get_extension_registry as get_extension_registry
    from common.plugin_sdk import get_logger as get_logger
    from common.plugin_sdk import get_plugin_manager as get_plugin_manager
    from common.plugin_sdk import get_runtime_route_registry as get_runtime_route_registry
    from common.plugin_sdk import get_sandbox_manager as get_sandbox_manager
    from common.plugin_sdk import get_storage_backend as get_storage_backend
    from common.plugin_sdk import is_valid_permission_name as is_valid_permission_name
    from common.plugin_sdk import list_capabilities as list_capabilities
    from common.plugin_sdk import list_event_handlers as list_event_handlers
    from common.plugin_sdk import load_order as load_order
    from common.plugin_sdk import load_package_locales as load_package_locales
    from common.plugin_sdk import load_package_manifest as load_package_manifest
    from common.plugin_sdk import permission_guard as permission_guard
    from common.plugin_sdk import permission_matches as permission_matches
    from common.plugin_sdk import publish_task as publish_task
    from common.plugin_sdk import register_as_period_task as register_as_period_task
    from common.plugin_sdk import register_capability as register_capability
    from common.plugin_sdk import register_contract as register_contract
    from common.plugin_sdk import register_event_handler as register_event_handler
    from common.plugin_sdk import register_permission_audit_hook as register_permission_audit_hook
    from common.plugin_sdk import register_standard_points as register_standard_points
    from common.plugin_sdk import register_storage_backend as register_storage_backend
    from common.plugin_sdk import require_human as require_human
    from common.plugin_sdk import require_permission as require_permission
    from common.plugin_sdk import resolve_contracts as resolve_contracts
    from common.plugin_sdk import resolve_plugin_order as resolve_plugin_order
    from common.plugin_sdk import restore_standard_point as restore_standard_point
    from common.plugin_sdk import security_scope as security_scope
    from common.plugin_sdk import shared_permissions as shared_permissions
    from common.plugin_sdk import translate_package_message as translate_package_message
    from common.plugin_sdk import unregister_capability as unregister_capability
    from common.plugin_sdk import unregister_contract as unregister_contract
    from common.plugin_sdk import unregister_event_handler as unregister_event_handler
    from common.plugin_sdk import unregister_permission_audit_hook as unregister_permission_audit_hook
    from common.plugin_sdk import validate_package_manifest as validate_package_manifest
    from common.plugin_sdk import validate_permission_name as validate_permission_name

__all__ = [
    "AI_ACTION_POINT",
    "APPROVAL_BIZ_RENDERER_POINT",
    "AUTH_POLICY_POINT",
    "ApprovalRequired",
    "AsyncJsonWebsocket",
    "BaseFilterSet",
    "BaseModelSerializer",
    "BaseModelSet",
    "CORE",
    "CAPABILITY_REGISTER",
    "CapabilityRecord",
    "CircuitBreaker",
    "CircularDependencyError",
    "ContractEntry",
    "ContractProvider",
    "ContractProviderRecord",
    "ContractRuntimeError",
    "ContractRuntimeRegistry",
    "ContractRequirement",
    "ContractResolution",
    "DATA_READ",
    "DATA_WRITE",
    "DbAuditModel",
    "DependencyProblem",
    "DependencyResolution",
    "DomainEvent",
    "DynamicPageNumber",
    "EVENT_PUBLISH",
    "EVENT_SUBSCRIBE",
    "EXPORT_FORMATTER_POINT",
    "EXTENSION_REGISTER",
    "EventHandlerRegistration",
    "ExtensionCallReport",
    "ExtensionContribution",
    "ExtensionFailure",
    "ExtensionHub",
    "ExtensionPointError",
    "ExtensionPointRegistry",
    "ExtensionPointSpec",
    "FILESYSTEM_READ",
    "FILESYSTEM_WRITE",
    "HOST_EVENT_PUBLISHER_TOKEN",
    "HOST_REQUEST_SERVICE_TOKEN",
    "HOST_SERVICE_TOKENS",
    "HOST_SETTINGS_READER_TOKEN",
    "HTTP_INTERCEPTOR_POINT",
    "HostEventPublisher",
    "HostRequestService",
    "HostSettingsReader",
    "InMemoryStorageBackend",
    "InProcessSandbox",
    "InvalidPermissionError",
    "InvalidPluginTransitionError",
    "LIFECYCLE_EVENT_NAME",
    "LIFECYCLE_HOOK_POINT",
    "LIFECYCLE_MANAGE",
    "MANIFEST_SCHEMA_VERSION",
    "MENU_PROVIDER_POINT",
    "ModuleSpec",
    "NETWORK_OUTBOUND",
    "NOTIFICATION_CHANNEL_POINT",
    "OPTIONAL",
    "PLUGIN_MODULE_FILENAME",
    "PLUGIN_SDK_VERSION",
    "PLUGIN_STATE_TRANSITIONS",
    "ROUTE_REGISTER",
    "PackageManifest",
    "PackageTranslator",
    "PermissionPolicy",
    "PluginContext",
    "PluginDependencyResolver",
    "PluginDescriptor",
    "PluginLifecycleError",
    "PluginLoadError",
    "PluginNotFoundError",
    "PluginPermissionError",
    "PluginRegistrationError",
    "PluginRuntimeManager",
    "PluginSecurityContext",
    "PluginState",
    "PluginStatus",
    "PluginStorage",
    "PluginValidationError",
    "RouteMatch",
    "RouteRecord",
    "RuntimeRouteError",
    "RuntimeRouteTypeError",
    "RuntimeRouteRegistry",
    "SANDBOX_SPAWN",
    "SEARCH_PROVIDER_POINT",
    "SERVICE_REGISTER",
    "SETTINGS_READ",
    "SETTINGS_WRITE",
    "STABLE_EXTENSION_POINTS",
    "STANDARD",
    "STANDARD_EXTENSION_POINTS",
    "STAT_KEYS",
    "StorageBackend",
    "StorageContextMixin",
    "SandboxDeclaration",
    "SandboxError",
    "SandboxManager",
    "SandboxPolicy",
    "SandboxResult",
    "SearchColumnsAction",
    "SearchFieldsAction",
    "ServiceContainer",
    "ServiceDescriptor",
    "ServiceError",
    "ServiceLifetime",
    "ServiceNotRegisteredError",
    "ServiceResolutionError",
    "ServiceScope",
    "SubprocessSandbox",
    "TRUST_LEVELS",
    "WILDCARD",
    "can_transition",
    "capability",
    "create_plugin_context",
    "current_security_context",
    "default_contract_provider",
    "describe_standard_points",
    "emit_event",
    "ensure_transition",
    "get_biz_syncer",
    "get_capability",
    "get_capability_record",
    "get_container",
    "get_extension_hub",
    "get_extension_registry",
    "get_logger",
    "get_plugin_manager",
    "get_runtime_route_registry",
    "get_sandbox_manager",
    "get_storage_backend",
    "is_valid_permission_name",
    "list_capabilities",
    "list_event_handlers",
    "load_order",
    "load_package_locales",
    "load_package_manifest",
    "permission_guard",
    "permission_matches",
    "publish_task",
    "register_as_period_task",
    "register_capability",
    "register_contract",
    "register_event_handler",
    "register_permission_audit_hook",
    "register_standard_points",
    "register_storage_backend",
    "require_human",
    "require_permission",
    "reset_capabilities",
    "reset_container",
    "reset_event_handlers",
    "reset_extension_points",
    "reset_permission_audit_hooks",
    "reset_plugin_manager",
    "reset_runtime_routes",
    "reset_sandbox_manager",
    "reset_storage_backend",
    "resolve_contracts",
    "resolve_plugin_order",
    "restore_standard_point",
    "security_scope",
    "shared_permissions",
    "translate_package_message",
    "unregister_capability",
    "unregister_contract",
    "unregister_event_handler",
    "unregister_permission_audit_hook",
    "validate_package_manifest",
    "validate_permission_name",
]

_SOURCE_MODULE = "common.plugin_sdk"

#: 已弃用的进程级重置钩子兼容导出：名字 → 提供方模块（正式夹具在 xadmin.testing）
_DEPRECATED_RESET_SOURCES: dict[str, str] = {
    "reset_capabilities": "common.core.capability",
    "reset_container": "common.core.plugin.container",
    "reset_event_handlers": "common.core.events",
    "reset_extension_points": "common.core.plugin.extension_points",
    "reset_permission_audit_hooks": "common.core.plugin.permissions",
    "reset_plugin_manager": "common.core.plugin.lifecycle",
    "reset_runtime_routes": "common.core.plugin.routes",
    "reset_sandbox_manager": "common.core.plugin.sandbox",
    "reset_storage_backend": "common.core.plugin.storage",
}


def _build_deprecated_reset(name: str, module_path: str) -> Any:
    """构造弃用兼容包装：调用时发 DeprecationWarning 并转发到提供方函数。"""

    def deprecated(*args: Any, **kwargs: Any) -> Any:
        import warnings
        from importlib import import_module

        warnings.warn(
            f"xadmin.sdk.{name} 已弃用：请改从 xadmin.testing 导入"
            f"（from xadmin.testing import {name}）；生产代码不应调用进程级重置钩子。",
            DeprecationWarning,
            stacklevel=2,
        )
        return getattr(import_module(module_path), name)(*args, **kwargs)

    deprecated.__name__ = name
    deprecated.__qualname__ = name
    deprecated.__module__ = __name__
    deprecated.__doc__ = f"已弃用：请改从 xadmin.testing 导入 {name}。"
    return deprecated


def __getattr__(name: str) -> Any:
    """按需从 ``common.plugin_sdk`` 解析稳定面符号并缓存为模块属性。"""
    if name not in __all__:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
            "（稳定 SDK 面未收录该名字；新能力先在内核 common.plugin_sdk 登记）"
        )
    module_path = _DEPRECATED_RESET_SOURCES.get(name)
    if module_path is not None:
        value = _build_deprecated_reset(name, module_path)
        globals()[name] = value
        return value
    from importlib import import_module

    value = getattr(import_module(_SOURCE_MODULE), name)
    globals()[name] = value
    return value
