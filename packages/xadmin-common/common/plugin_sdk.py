#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""二开插件稳定导入面（框架 SDK 门面）。

插件（``examples/plugins/`` 与外部二开包）的**全部**后端能力都从这里取，
不要直接依赖内核内部实现路径。实现模块会随重构按域拆分（例如
``common/core/modelset/metadata.py`` 是从 ``modelset.py`` 拆出来的），
而本模块给出的名字不会移动。

稳定性契约：

1. **稳定面，新增不删**：新能力以「新增导出名」的方式进入本模块；
   确需废弃时先在文档与本模块 docstring 标注废弃原因，保留**至少两个小版本**
   的过渡期（期间行为与对象身份不变），之后才移除；
2. **只做再导出，不复制实现**：每个名字都是 ``from ... import name as name``，
   与源对象 ``is`` 同一（打补丁 / 注入 / 类型判定都不会因门面而错位）；
3. ``PLUGIN_SDK_VERSION`` 是这一面的代次：只有破坏性变更（改名 / 语义变化 /
   移除）才递增，常规新增能力不递增。

业务域能力（身份域 / 通知域 / 审批域的少量符号）走 PEP 562 惰性解析：框架层
``common`` 只能经 ``common/contracts.py`` 消费业务 app（跨 app import 门禁），
因此这些名字在**首次访问**时才解析，取到的仍是源模块的同一对象。
"""

from typing import Any

from common.celery.decorator import register_as_period_task as register_as_period_task
from common.contracts import default_contract_provider as default_contract_provider
from common.contracts import register_contract as register_contract
from common.contracts import unregister_contract as unregister_contract
from common.core.approval import ApprovalRequired as ApprovalRequired
from common.core.capability import CapabilityRecord as CapabilityRecord
from common.core.capability import capability as capability
from common.core.capability import get_capability as get_capability
from common.core.capability import get_capability_record as get_capability_record
from common.core.capability import list_capabilities as list_capabilities
from common.core.capability import register_capability as register_capability
from common.core.capability import unregister_capability as unregister_capability
from common.core.events import DomainEvent as DomainEvent
from common.core.events import EventHandlerRegistration as EventHandlerRegistration
from common.core.events import emit_event as emit_event
from common.core.events import list_event_handlers as list_event_handlers
from common.core.events import register_event_handler as register_event_handler
from common.core.events import unregister_event_handler as unregister_event_handler
from common.core.models import DbAuditModel as DbAuditModel
from common.core.modules import CORE as CORE
from common.core.modules import OPTIONAL as OPTIONAL
from common.core.modules import STANDARD as STANDARD
from common.core.modules import ModuleSpec as ModuleSpec
from common.core.package import MANIFEST_SCHEMA_VERSION as MANIFEST_SCHEMA_VERSION
from common.core.package import PackageManifest as PackageManifest
from common.core.package import load_package_manifest as load_package_manifest
from common.core.package import validate_package_manifest as validate_package_manifest
from common.core.package.contracts import ContractEntry as ContractEntry
from common.core.package.contracts import ContractProvider as ContractProvider
from common.core.package.contracts import ContractRequirement as ContractRequirement
from common.core.package.contracts import ContractResolution as ContractResolution
from common.core.package.contracts import resolve_contracts as resolve_contracts
from common.core.package.i18n import PackageTranslator as PackageTranslator
from common.core.package.i18n import load_package_locales as load_package_locales
from common.core.package.i18n import translate_package_message as translate_package_message
from common.core.package.models import SandboxDeclaration as SandboxDeclaration
from common.core.package.models import is_valid_permission_name as is_valid_permission_name
from common.core.pagination import DynamicPageNumber as DynamicPageNumber
from common.core.permission_meta import shared_permissions as shared_permissions
from common.core.plugin.container import CircularDependencyError as CircularDependencyError
from common.core.plugin.container import ServiceContainer as ServiceContainer
from common.core.plugin.container import ServiceDescriptor as ServiceDescriptor
from common.core.plugin.container import ServiceError as ServiceError
from common.core.plugin.container import ServiceLifetime as ServiceLifetime
from common.core.plugin.container import ServiceNotRegisteredError as ServiceNotRegisteredError
from common.core.plugin.container import ServiceResolutionError as ServiceResolutionError
from common.core.plugin.container import ServiceScope as ServiceScope
from common.core.plugin.container import get_container as get_container
from common.core.plugin.context import PluginContext as PluginContext
from common.core.plugin.context import create_plugin_context as create_plugin_context
from common.core.plugin.contracts_runtime import ContractProviderRecord as ContractProviderRecord
from common.core.plugin.contracts_runtime import ContractRuntimeError as ContractRuntimeError
from common.core.plugin.contracts_runtime import ContractRuntimeRegistry as ContractRuntimeRegistry
from common.core.plugin.dependencies import DependencyProblem as DependencyProblem
from common.core.plugin.dependencies import DependencyResolution as DependencyResolution
from common.core.plugin.dependencies import PluginDependencyResolver as PluginDependencyResolver
from common.core.plugin.dependencies import load_order as load_order
from common.core.plugin.dependencies import resolve_plugin_order as resolve_plugin_order
from common.core.plugin.extension_points import ExtensionCallReport as ExtensionCallReport
from common.core.plugin.extension_points import ExtensionContribution as ExtensionContribution
from common.core.plugin.extension_points import ExtensionFailure as ExtensionFailure
from common.core.plugin.extension_points import ExtensionPointError as ExtensionPointError
from common.core.plugin.extension_points import ExtensionPointRegistry as ExtensionPointRegistry
from common.core.plugin.extension_points import ExtensionPointSpec as ExtensionPointSpec
from common.core.plugin.extension_points import get_extension_registry as get_extension_registry
from common.core.plugin.host_services import HOST_EVENT_PUBLISHER_TOKEN as HOST_EVENT_PUBLISHER_TOKEN
from common.core.plugin.host_services import HOST_REQUEST_SERVICE_TOKEN as HOST_REQUEST_SERVICE_TOKEN
from common.core.plugin.host_services import HOST_SERVICE_TOKENS as HOST_SERVICE_TOKENS
from common.core.plugin.host_services import HOST_SETTINGS_READER_TOKEN as HOST_SETTINGS_READER_TOKEN
from common.core.plugin.host_services import HostEventPublisher as HostEventPublisher
from common.core.plugin.host_services import HostRequestService as HostRequestService
from common.core.plugin.host_services import HostSettingsReader as HostSettingsReader
from common.core.plugin.hub import ExtensionHub as ExtensionHub
from common.core.plugin.hub import get_extension_hub as get_extension_hub
from common.core.plugin.lifecycle import LIFECYCLE_EVENT_NAME as LIFECYCLE_EVENT_NAME
from common.core.plugin.lifecycle import PLUGIN_MODULE_FILENAME as PLUGIN_MODULE_FILENAME
from common.core.plugin.lifecycle import PLUGIN_STATE_TRANSITIONS as PLUGIN_STATE_TRANSITIONS
from common.core.plugin.lifecycle import InvalidPluginTransitionError as InvalidPluginTransitionError
from common.core.plugin.lifecycle import PluginDescriptor as PluginDescriptor
from common.core.plugin.lifecycle import PluginLifecycleError as PluginLifecycleError
from common.core.plugin.lifecycle import PluginLoadError as PluginLoadError
from common.core.plugin.lifecycle import PluginNotFoundError as PluginNotFoundError
from common.core.plugin.lifecycle import PluginRegistrationError as PluginRegistrationError
from common.core.plugin.lifecycle import PluginRuntimeManager as PluginRuntimeManager
from common.core.plugin.lifecycle import PluginState as PluginState
from common.core.plugin.lifecycle import PluginStatus as PluginStatus
from common.core.plugin.lifecycle import PluginValidationError as PluginValidationError
from common.core.plugin.lifecycle import can_transition as can_transition
from common.core.plugin.lifecycle import ensure_transition as ensure_transition
from common.core.plugin.lifecycle import get_plugin_manager as get_plugin_manager
from common.core.plugin.permissions import CAPABILITY_REGISTER as CAPABILITY_REGISTER
from common.core.plugin.permissions import DATA_READ as DATA_READ
from common.core.plugin.permissions import DATA_WRITE as DATA_WRITE
from common.core.plugin.permissions import EVENT_PUBLISH as EVENT_PUBLISH
from common.core.plugin.permissions import EVENT_SUBSCRIBE as EVENT_SUBSCRIBE
from common.core.plugin.permissions import EXTENSION_REGISTER as EXTENSION_REGISTER
from common.core.plugin.permissions import FILESYSTEM_READ as FILESYSTEM_READ
from common.core.plugin.permissions import FILESYSTEM_WRITE as FILESYSTEM_WRITE
from common.core.plugin.permissions import LIFECYCLE_MANAGE as LIFECYCLE_MANAGE
from common.core.plugin.permissions import NETWORK_OUTBOUND as NETWORK_OUTBOUND
from common.core.plugin.permissions import ROUTE_REGISTER as ROUTE_REGISTER
from common.core.plugin.permissions import SANDBOX_SPAWN as SANDBOX_SPAWN
from common.core.plugin.permissions import SERVICE_REGISTER as SERVICE_REGISTER
from common.core.plugin.permissions import SETTINGS_READ as SETTINGS_READ
from common.core.plugin.permissions import SETTINGS_WRITE as SETTINGS_WRITE
from common.core.plugin.permissions import TRUST_LEVELS as TRUST_LEVELS
from common.core.plugin.permissions import WILDCARD as WILDCARD
from common.core.plugin.permissions import InvalidPermissionError as InvalidPermissionError
from common.core.plugin.permissions import PermissionPolicy as PermissionPolicy
from common.core.plugin.permissions import PluginPermissionError as PluginPermissionError
from common.core.plugin.permissions import PluginSecurityContext as PluginSecurityContext
from common.core.plugin.permissions import current_security_context as current_security_context
from common.core.plugin.permissions import permission_guard as permission_guard
from common.core.plugin.permissions import permission_matches as permission_matches
from common.core.plugin.permissions import register_permission_audit_hook as register_permission_audit_hook
from common.core.plugin.permissions import require_permission as require_permission
from common.core.plugin.permissions import security_scope as security_scope
from common.core.plugin.permissions import unregister_permission_audit_hook as unregister_permission_audit_hook
from common.core.plugin.permissions import validate_permission_name as validate_permission_name
from common.core.plugin.route_prefix import RuntimeRouteError as RuntimeRouteError
from common.core.plugin.route_prefix import RuntimeRouteTypeError as RuntimeRouteTypeError
from common.core.plugin.routes import RouteMatch as RouteMatch
from common.core.plugin.routes import RouteRecord as RouteRecord
from common.core.plugin.routes import RuntimeRouteRegistry as RuntimeRouteRegistry
from common.core.plugin.routes import get_runtime_route_registry as get_runtime_route_registry
from common.core.plugin.sandbox import STAT_KEYS as STAT_KEYS
from common.core.plugin.sandbox import CircuitBreaker as CircuitBreaker
from common.core.plugin.sandbox import InProcessSandbox as InProcessSandbox
from common.core.plugin.sandbox import SandboxError as SandboxError
from common.core.plugin.sandbox import SandboxManager as SandboxManager
from common.core.plugin.sandbox import SandboxPolicy as SandboxPolicy
from common.core.plugin.sandbox import SandboxResult as SandboxResult
from common.core.plugin.sandbox import SubprocessSandbox as SubprocessSandbox
from common.core.plugin.sandbox import get_sandbox_manager as get_sandbox_manager
from common.core.plugin.standard_points import AI_ACTION_POINT as AI_ACTION_POINT
from common.core.plugin.standard_points import APPROVAL_BIZ_RENDERER_POINT as APPROVAL_BIZ_RENDERER_POINT
from common.core.plugin.standard_points import AUTH_POLICY_POINT as AUTH_POLICY_POINT
from common.core.plugin.standard_points import EXPORT_FORMATTER_POINT as EXPORT_FORMATTER_POINT
from common.core.plugin.standard_points import HTTP_INTERCEPTOR_POINT as HTTP_INTERCEPTOR_POINT
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT as LIFECYCLE_HOOK_POINT
from common.core.plugin.standard_points import MENU_PROVIDER_POINT as MENU_PROVIDER_POINT
from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT as NOTIFICATION_CHANNEL_POINT
from common.core.plugin.standard_points import SEARCH_PROVIDER_POINT as SEARCH_PROVIDER_POINT
from common.core.plugin.standard_points import STABLE_EXTENSION_POINTS as STABLE_EXTENSION_POINTS
from common.core.plugin.standard_points import STANDARD_EXTENSION_POINTS as STANDARD_EXTENSION_POINTS
from common.core.plugin.standard_points import describe_standard_points as describe_standard_points
from common.core.plugin.standard_points import register_standard_points as register_standard_points
from common.core.plugin.standard_points import restore_standard_point as restore_standard_point
from common.core.plugin.storage import InMemoryStorageBackend as InMemoryStorageBackend
from common.core.plugin.storage import PluginStorage as PluginStorage
from common.core.plugin.storage import StorageBackend as StorageBackend
from common.core.plugin.storage import StorageContextMixin as StorageContextMixin
from common.core.plugin.storage import get_storage_backend as get_storage_backend
from common.core.plugin.storage import register_storage_backend as register_storage_backend
from common.utils import get_logger as get_logger

#: 插件 SDK 稳定面的代次（破坏性变更才递增；常规新增能力不递增）。
PLUGIN_SDK_VERSION = "1"

#: 惰性导出表：名字 → 提供方模块。业务域符号不在此模块级 import，
#: 保持框架层「业务消费统一经 contracts 缝」的方向约束；首次访问后缓存进模块 globals。
_LAZY_EXPORTS: dict[str, str] = {
    # 匿名写端点的人机校验入口（场景 / 动作常量见 captcha.const）
    "require_human": "identity.utils.auth.captcha",
    # 通知扇出任务：插件自带消息类型时用它异步投递
    "publish_task": "notifications.notifications",
    # 审批终态回写：回写函数本身在插件 config.py 的 APPROVAL_BIZ_SYNCERS 声明，
    # 这里只导出解析入口（自测 / 诊断用）
    "get_biz_syncer": "approval.biz_sync",
    # 以下基类所依赖模块在 import 期会解析业务契约（DataPermission / 数据范围等）；
    # 惰性导出避免仅导入 SDK / CLI 文件命令就触发宿主业务 app 模型注册。
    "BaseFilterSet": "common.core.filter",
    "BaseModelSet": "common.core.modelset",
    "SearchColumnsAction": "common.core.modelset",
    "SearchFieldsAction": "common.core.modelset",
    "BaseModelSerializer": "common.core.serializers",
    # 内核 WS 基类：插件消费器用 reject(code)（先 accept 再 close），不依赖宿主业务 app
    "AsyncJsonWebsocket": "common.core.ws.base",
}

#: 稳定面清单 = 模块级再导出 + 惰性导出表（后者经 ``*`` 展开，不重复抄名字）。
__all__ = [
    "AI_ACTION_POINT",
    "APPROVAL_BIZ_RENDERER_POINT",
    "AUTH_POLICY_POINT",
    "CORE",
    "CAPABILITY_REGISTER",
    "DATA_READ",
    "DATA_WRITE",
    "EVENT_PUBLISH",
    "EVENT_SUBSCRIBE",
    "EXPORT_FORMATTER_POINT",
    "EXTENSION_REGISTER",
    "FILESYSTEM_READ",
    "FILESYSTEM_WRITE",
    "HOST_EVENT_PUBLISHER_TOKEN",
    "HOST_REQUEST_SERVICE_TOKEN",
    "HOST_SERVICE_TOKENS",
    "HOST_SETTINGS_READER_TOKEN",
    "HostEventPublisher",
    "HostRequestService",
    "HostSettingsReader",
    "HTTP_INTERCEPTOR_POINT",
    "LIFECYCLE_EVENT_NAME",
    "LIFECYCLE_HOOK_POINT",
    "LIFECYCLE_MANAGE",
    "MANIFEST_SCHEMA_VERSION",
    "MENU_PROVIDER_POINT",
    "NETWORK_OUTBOUND",
    "NOTIFICATION_CHANNEL_POINT",
    "OPTIONAL",
    "PLUGIN_MODULE_FILENAME",
    "PLUGIN_SDK_VERSION",
    "PLUGIN_STATE_TRANSITIONS",
    "ROUTE_REGISTER",
    "SANDBOX_SPAWN",
    "SEARCH_PROVIDER_POINT",
    "SERVICE_REGISTER",
    "SETTINGS_READ",
    "SETTINGS_WRITE",
    "STANDARD",
    "STABLE_EXTENSION_POINTS",
    "STANDARD_EXTENSION_POINTS",
    "STAT_KEYS",
    "StorageBackend",
    "StorageContextMixin",
    "TRUST_LEVELS",
    "WILDCARD",
    "ApprovalRequired",
    "CapabilityRecord",
    "CircularDependencyError",
    "ContractEntry",
    "ContractProvider",
    "ContractProviderRecord",
    "ContractRuntimeError",
    "ContractRuntimeRegistry",
    "ContractRequirement",
    "ContractResolution",
    "DbAuditModel",
    "DependencyProblem",
    "DependencyResolution",
    "DomainEvent",
    "DynamicPageNumber",
    "EventHandlerRegistration",
    "ExtensionCallReport",
    "ExtensionContribution",
    "ExtensionFailure",
    "ExtensionHub",
    "ExtensionPointError",
    "ExtensionPointRegistry",
    "ExtensionPointSpec",
    "InMemoryStorageBackend",
    "InProcessSandbox",
    "InvalidPermissionError",
    "InvalidPluginTransitionError",
    "ModuleSpec",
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
    "SandboxDeclaration",
    "SandboxError",
    "SandboxManager",
    "SandboxPolicy",
    "SandboxResult",
    "ServiceContainer",
    "ServiceDescriptor",
    "ServiceError",
    "ServiceLifetime",
    "ServiceNotRegisteredError",
    "ServiceResolutionError",
    "ServiceScope",
    "SubprocessSandbox",
    "CircuitBreaker",
    "can_transition",
    "capability",
    "create_plugin_context",
    "current_security_context",
    "default_contract_provider",
    "describe_standard_points",
    "emit_event",
    "ensure_transition",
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
    "register_as_period_task",
    "register_capability",
    "register_contract",
    "register_event_handler",
    "register_permission_audit_hook",
    "register_standard_points",
    "register_storage_backend",
    "require_permission",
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
    *_LAZY_EXPORTS,
]


def __getattr__(name: str) -> Any:
    """惰性解析 ``_LAZY_EXPORTS`` 中的业务域符号（PEP 562）。

    只在首次访问时 import 提供方并缓存同一对象；未收录名字仍抛
    ``AttributeError``——稳定面不因属性访问而扩大。
    """
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
            "（插件 SDK 稳定面未收录该名字；新能力请在内核登记后加到这里）"
        )
    from importlib import import_module

    value = getattr(import_module(module_path), name)
    globals()[name] = value  # 首次访问后缓存为模块属性
    return value
