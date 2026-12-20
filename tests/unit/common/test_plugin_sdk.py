# -*- coding: utf-8 -*-
"""插件 SDK 稳定面守护（``packages/xadmin-common/common/plugin_sdk.py``）。

门面存在的意义是「插件不依赖内核内部实现路径」，所以这里锁三件事：

1. ``__all__`` 里每个名字都取得到，且与提供方模块解析出**同一对象**（防手抄实现
   / 提供方改名后静默失效）；
2. 每个带 ``__module__`` 的对象确属其提供方包（``__module__`` 是证据，不是
   本模块路径），字符串常量（模块等级 / 版本）单独校验取值；
3. 稳定面不含内核私有名，且门面文件除 ``__getattr__`` 外**不定义任何实现**
   （复制实现即失去「同一对象」语义，这里直接拦下）。
"""

import ast
import re
from importlib import import_module
from pathlib import Path

import pytest

import common.plugin_sdk as plugin_sdk

#: 稳定导出名 → 提供方模块（模块等级常量与版本号另行单测）。
SOURCES = {
    "default_contract_provider": "common.contracts",
    "register_contract": "common.contracts",
    "unregister_contract": "common.contracts",
    "ModuleSpec": "common.core.modules",
    "CORE": "common.core.modules",
    "STANDARD": "common.core.modules",
    "OPTIONAL": "common.core.modules",
    "MANIFEST_SCHEMA_VERSION": "common.core.package.manifest",
    "PackageManifest": "common.core.package.models",
    "load_package_manifest": "common.core.package.manifest",
    "validate_package_manifest": "common.core.package.manifest_checks",
    "ContractEntry": "common.core.package.contracts",
    "ContractProvider": "common.core.package.contracts",
    "ContractRequirement": "common.core.package.contracts",
    "ContractResolution": "common.core.package.contracts",
    "resolve_contracts": "common.core.package.contracts",
    "PackageTranslator": "common.core.package.i18n",
    "load_package_locales": "common.core.package.i18n",
    "translate_package_message": "common.core.package.i18n",
    "SearchFieldsAction": "common.core.modelset",
    "SearchColumnsAction": "common.core.modelset",
    "BaseModelSet": "common.core.modelset",
    "BaseModelSerializer": "common.core.serializers",
    "BaseFilterSet": "common.core.filter",
    "AsyncJsonWebsocket": "common.core.ws.base",
    "DbAuditModel": "common.core.models",
    "DynamicPageNumber": "common.core.pagination",
    "shared_permissions": "common.core.permission_meta",
    "ApprovalRequired": "common.core.approval",
    "CapabilityRecord": "common.core.capability",
    "capability": "common.core.capability",
    "get_capability": "common.core.capability",
    "get_capability_record": "common.core.capability",
    "list_capabilities": "common.core.capability",
    "register_capability": "common.core.capability",
    "unregister_capability": "common.core.capability",
    "DomainEvent": "common.core.events",
    "EventHandlerRegistration": "common.core.events",
    "emit_event": "common.core.events",
    "list_event_handlers": "common.core.events",
    "register_event_handler": "common.core.events",
    "unregister_event_handler": "common.core.events",
    "register_as_period_task": "common.celery.decorator",
    "get_logger": "common.utils",
    "require_human": "identity.utils.auth.captcha",
    "publish_task": "notifications.notifications",
    "get_biz_syncer": "approval.biz_sync",
}

# 插件运行时框架稳定面来源（按模块分组，保持与 plugin_sdk 导入同源）
_FRAMEWORK_SOURCES: dict[str, tuple[str, ...]] = {
    "common.core.plugin.container": (
        "ServiceLifetime",
        "ServiceDescriptor",
        "ServiceContainer",
        "ServiceScope",
        "get_container",
    ),
    "common.core.plugin.service_errors": (
        "ServiceError",
        "ServiceNotRegisteredError",
        "CircularDependencyError",
        "ServiceResolutionError",
    ),
    "common.core.plugin.extension_point_models": (
        "ExtensionPointError",
        "ExtensionPointSpec",
        "ExtensionContribution",
        "ExtensionFailure",
        "ExtensionCallReport",
    ),
    "common.core.plugin.extension_points": (
        "ExtensionPointRegistry",
        "get_extension_registry",
    ),
    "common.core.plugin.hub": (
        "ExtensionHub",
        "get_extension_hub",
    ),
    "common.core.plugin.contracts_runtime": (
        "ContractProviderRecord",
        "ContractRuntimeError",
        "ContractRuntimeRegistry",
    ),
    "common.core.plugin.host_services": (
        "HOST_EVENT_PUBLISHER_TOKEN",
        "HOST_REQUEST_SERVICE_TOKEN",
        "HOST_SERVICE_TOKENS",
        "HOST_SETTINGS_READER_TOKEN",
        "HostEventPublisher",
        "HostRequestService",
        "HostSettingsReader",
    ),
    "common.core.plugin.standard_points": (
        "LIFECYCLE_HOOK_POINT",
        "AUTH_POLICY_POINT",
        "SEARCH_PROVIDER_POINT",
        "EXPORT_FORMATTER_POINT",
        "NOTIFICATION_CHANNEL_POINT",
        "AI_ACTION_POINT",
        "APPROVAL_BIZ_RENDERER_POINT",
        "MENU_PROVIDER_POINT",
        "HTTP_INTERCEPTOR_POINT",
        "STABLE_EXTENSION_POINTS",
        "STANDARD_EXTENSION_POINTS",
        "restore_standard_point",
        "register_standard_points",
        "describe_standard_points",
    ),
    "common.core.plugin.sandbox_core": (
        "STAT_KEYS",
        "CircuitBreaker",
        "SandboxError",
        "SandboxPolicy",
        "SandboxResult",
    ),
    "common.core.plugin.sandbox_inprocess": ("InProcessSandbox",),
    "common.core.plugin.sandbox_subprocess": ("SubprocessSandbox",),
    "common.core.plugin.sandbox": (
        "SandboxManager",
        "get_sandbox_manager",
    ),
    "common.core.plugin.route_prefix": ("RuntimeRouteError", "RuntimeRouteTypeError"),
    "common.core.plugin.routes": (
        "RouteMatch",
        "RouteRecord",
        "RuntimeRouteRegistry",
        "get_runtime_route_registry",
    ),
    "common.core.plugin.storage": (
        "PluginStorage",
        "StorageBackend",
        "StorageContextMixin",
        "InMemoryStorageBackend",
        "get_storage_backend",
        "register_storage_backend",
    ),
    "common.core.plugin.permissions": (
        "WILDCARD",
        "LIFECYCLE_MANAGE",
        "EXTENSION_REGISTER",
        "EVENT_SUBSCRIBE",
        "EVENT_PUBLISH",
        "CAPABILITY_REGISTER",
        "SERVICE_REGISTER",
        "ROUTE_REGISTER",
        "SETTINGS_READ",
        "SETTINGS_WRITE",
        "DATA_READ",
        "DATA_WRITE",
        "NETWORK_OUTBOUND",
        "FILESYSTEM_READ",
        "FILESYSTEM_WRITE",
        "SANDBOX_SPAWN",
        "TRUST_LEVELS",
        "PluginPermissionError",
        "InvalidPermissionError",
        "validate_permission_name",
        "permission_matches",
        "PluginSecurityContext",
        "PermissionPolicy",
        "current_security_context",
        "security_scope",
        "register_permission_audit_hook",
        "unregister_permission_audit_hook",
        "require_permission",
        "permission_guard",
    ),
    "common.core.plugin.dependencies": (
        "DependencyProblem",
        "DependencyResolution",
        "resolve_plugin_order",
        "PluginDependencyResolver",
        "load_order",
    ),
    "common.core.plugin.context": (
        "PluginContext",
        "create_plugin_context",
    ),
    "common.core.plugin.lifecycle": (
        "LIFECYCLE_EVENT_NAME",
        "PLUGIN_MODULE_FILENAME",
        "PLUGIN_STATE_TRANSITIONS",
        "get_plugin_manager",
    ),
    "common.core.plugin.lifecycle_errors": (
        "InvalidPluginTransitionError",
        "PluginLifecycleError",
        "PluginLoadError",
        "PluginNotFoundError",
        "PluginRegistrationError",
        "PluginState",
        "PluginValidationError",
        "can_transition",
        "ensure_transition",
    ),
    "common.core.plugin.lifecycle_models": (
        "PluginDescriptor",
        "PluginStatus",
    ),
    "common.core.plugin.lifecycle_runtime": ("PluginRuntimeManager",),
    "common.core.package.models": (
        "SandboxDeclaration",
        "is_valid_permission_name",
    ),
}
for _module_path, _names in _FRAMEWORK_SOURCES.items():
    for _name in _names:
        SOURCES[_name] = _module_path

#: 9 个进程级重置钩子：生产 SDK 面不再导出，正式位置是 xadmin.testing；
#: xadmin.sdk 保留同名兼容导出（调用发 DeprecationWarning）。
RESET_SOURCES = {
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


@pytest.mark.django_db
class TestPluginSdkStableSurface:
    def test_dunder_all_matches_declared_sources(self):
        assert set(plugin_sdk.__all__) == set(SOURCES) | {"PLUGIN_SDK_VERSION"}
        assert len(plugin_sdk.__all__) == len(set(plugin_sdk.__all__))

    def test_every_name_resolves_to_same_object_as_source(self):
        """往返恒等：门面取值与直接取提供方必须是同一对象（含惰性导出的业务域符号）。"""
        for name, module_path in SOURCES.items():
            value = getattr(plugin_sdk, name)
            assert value is getattr(import_module(module_path), name), name

    def test_lazy_lookup_cached_in_module_globals(self):
        """惰性符号首次访问后缓存为模块属性：二次访问不再走 ``__getattr__``。"""
        for name in plugin_sdk._LAZY_EXPORTS:
            assert plugin_sdk.__dict__[name] is getattr(plugin_sdk, name), name

    def test_module_attribute_points_to_provider_package(self):
        """``__module__`` 必须落在提供方包内（证明是再导出而非在本门面重新定义）。"""
        for name, module_path in SOURCES.items():
            value = getattr(plugin_sdk, name)
            module_name = getattr(value, "__module__", None)
            if module_name is None:  # 模块等级常量是纯字符串
                continue
            assert module_name == module_path or module_name.startswith(f"{module_path}."), (
                f"{name} 的 __module__={module_name} 不在提供方 {module_path} 内"
            )

    def test_module_levels_and_version_values(self):
        assert (plugin_sdk.CORE, plugin_sdk.STANDARD, plugin_sdk.OPTIONAL) == ("core", "standard", "optional")
        assert plugin_sdk.PLUGIN_SDK_VERSION == "1"

    def test_undeclared_name_unreachable(self):
        with pytest.raises(AttributeError):
            plugin_sdk.not_a_sdk_name  # noqa: B018 故意触发的属性访问


class TestPluginSdkNoImplementationCopy:
    def test_all_names_are_public(self):
        public = [name for name in plugin_sdk.__all__ if not name.startswith("_")]
        assert public == plugin_sdk.__all__

    def test_no_kernel_private_names_exported(self):
        """内核私有名（下划线开头 / 拆分前的实现类）不进稳定面。"""
        private = {"_CONTRACT_PROVIDERS", "_PRESET_LEVELS", "MODULES", "module_index"}
        assert private.isdisjoint(plugin_sdk.__all__)
        assert [name for name in plugin_sdk.__all__ if re.match(r"^_[a-z]", name)] == []

    def test_facade_defines_no_implementation(self):
        """门面文件只允许 ``__getattr__``，不得出现复制的实现（函数 / 类 / 赋值）。"""
        tree = ast.parse(Path(plugin_sdk.__file__).read_text(encoding="utf-8"))
        defined = {
            node.name for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        }
        assert defined <= {"__getattr__"}
        # 模块级赋值只允许：版本常量、惰性导出表、__all__
        assigned = {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        assert assigned <= {"PLUGIN_SDK_VERSION", "_LAZY_EXPORTS", "__all__"}

    def test_lazy_exports_declare_module_paths(self):
        """惰性导出表是「名字 → 模块路径」声明，且每个名字都在 __all__ 里。"""
        for name, module_path in plugin_sdk._LAZY_EXPORTS.items():
            assert name in plugin_sdk.__all__, name
            assert module_path == SOURCES[name], name


class TestResetHooksLiveInTestingNamespace:
    def test_production_sdk_no_longer_exports_reset_hooks(self):
        assert set(RESET_SOURCES).isdisjoint(plugin_sdk.__all__)
        for name in RESET_SOURCES:
            assert not hasattr(plugin_sdk, name), name

    def test_xadmin_testing_exposes_reset_hooks_as_fixtures(self):
        import xadmin.testing as xadmin_testing

        for name, module_path in RESET_SOURCES.items():
            assert name in xadmin_testing.__all__, name
            assert getattr(xadmin_testing, name) is getattr(import_module(module_path), name), name

    def test_xadmin_sdk_keeps_deprecated_compat_exports(self, monkeypatch):
        import xadmin.sdk as sdk

        sentinel = object()
        for name, module_path in RESET_SOURCES.items():
            assert name in sdk.__all__, name
            compat = getattr(sdk, name)
            assert callable(compat), name
            monkeypatch.setattr(import_module(module_path), name, lambda *args, **kwargs: sentinel)
            with pytest.warns(DeprecationWarning, match="xadmin.testing"):
                assert compat() is sentinel
