#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时管理器（生命周期状态机 / 热加载 / 热卸载 / 热更新）.

插件作者契约（``plugin.py`` 可选同步导出函数，均在权限作用域内经沙箱执行）：

- ``register(ctx)``：启用时装配回调（首次启用与每次禁用后重新启用都会调用）；
- ``on_load(ctx)``：模块加载完成回调；
- ``on_enable(ctx)`` / ``on_disable(ctx)``：启用 / 禁用回调；
- ``on_unload(ctx)``：卸载回调；
- ``handle_hook(event, payload)``：本插件生命周期转换时的可选通知（异常隔离）。

回调统一经 ``PluginContext.execute`` 执行（异常 / 超时 / 熔断转 ``SandboxResult``，
不再向外抛原始异常）；回调失败按阶段清理并置 ``failed`` 或回滚旧版本，不影响宿主
与其他插件。每次状态转换向 ``core.lifecycle.hook`` 扩展点广播、发
``core.plugin.lifecycle`` 领域事件并调用审计回调（均为故障隔离）。
"""

from __future__ import annotations

import itertools
import threading
import types
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common.core.package import (
    PackageManifest,
    Problem,
    load_package_manifest,
    validate_package_manifest,
)
from common.core.package import host_version as package_host_version
from common.core.plugin.container import ServiceContainer, get_container
from common.core.plugin.context import PluginContext, create_plugin_context, sandbox_policy_from_manifest
from common.core.plugin.dependencies import DependencyResolution, resolve_plugin_order
from common.core.plugin.extension_points import ExtensionPointRegistry, get_extension_registry
from common.core.plugin.lifecycle_errors import (
    PluginLoadError,
    PluginNotFoundError,
    PluginRegistrationError,
    PluginState,
    PluginValidationError,
    ensure_transition,
    error_message,
)
from common.core.plugin.lifecycle_events import LIFECYCLE_EVENT_NAME as LIFECYCLE_EVENT_NAME
from common.core.plugin.lifecycle_events import notify_lifecycle
from common.core.plugin.lifecycle_hotswap import reload_plugin, update_plugin
from common.core.plugin.lifecycle_loader import (
    get_callback,
    load_plugin_module,
    resolve_module_file,
    unload_plugin_module,
)
from common.core.plugin.lifecycle_models import (
    PluginDescriptor,
    PluginRecord,
    PluginStatus,
    copy_status,
    status_from_descriptor,
)
from common.core.plugin.lifecycle_observability import describe_plugin, health_snapshot
from common.core.plugin.permissions import PermissionPolicy
from common.core.plugin.sandbox import SandboxManager, get_sandbox_manager
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT, restore_standard_point
from common.utils import get_logger

logger = get_logger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sdk_backend_version() -> str:
    from common.plugin_sdk import PLUGIN_SDK_VERSION

    return PLUGIN_SDK_VERSION


def _manifest_root(manifest: PackageManifest, fallback: Path | None = None) -> Path:
    root = getattr(manifest, "root", None)
    if isinstance(root, (str, Path)) and str(root) not in ("", "."):
        return Path(root)
    return fallback if fallback is not None else Path()


class PluginRuntimeManager:
    """线程安全的插件运行时管理器（注册 / 加载 / 启用 / 禁用 / 卸载 / 热重载 / 热更新）。"""

    def __init__(
        self,
        *,
        container: ServiceContainer | None = None,
        extension_registry: ExtensionPointRegistry | None = None,
        sandbox_manager: SandboxManager | None = None,
        permission_policy: PermissionPolicy | None = None,
    ) -> None:
        self._host_container = container or get_container()
        self._extension_registry = extension_registry or get_extension_registry()
        self._sandbox_manager = sandbox_manager or get_sandbox_manager()
        self._permission_policy = permission_policy or PermissionPolicy()
        restore_standard_point(self._extension_registry, LIFECYCLE_HOOK_POINT)
        self._lock = threading.RLock()
        self._records: dict[str, PluginRecord] = {}
        self._generation = itertools.count(1)
        self._audit_hooks: list[Callable[[dict[str, Any]], None]] = []
        self._last_transition: dict[str, Any] | None = None

    # ------------------------------------------------------------ 只读属性

    @property
    def container(self) -> ServiceContainer:
        return self._host_container

    @property
    def extension_registry(self) -> ExtensionPointRegistry:
        return self._extension_registry

    @property
    def sandbox_manager(self) -> SandboxManager:
        return self._sandbox_manager

    @property
    def permission_policy(self) -> PermissionPolicy:
        return self._permission_policy

    @property
    def last_transition(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_transition) if self._last_transition is not None else None

    # ------------------------------------------------------------ 注册与描述符

    def _require(self, package_id: str) -> PluginRecord:
        record = self._records.get(package_id)
        if record is None:
            raise PluginNotFoundError(package_id)
        return record

    @staticmethod
    def _manifest_root_for(manifest: PackageManifest, fallback: Path | None = None) -> Path:
        return _manifest_root(manifest, fallback)

    @staticmethod
    def now() -> str:
        return _now()

    def _next_generation(self) -> int:
        return next(self._generation)

    @staticmethod
    def _validate_manifest(manifest: PackageManifest) -> None:
        problems: list[Problem] = validate_package_manifest(
            manifest,
            host_version=package_host_version(),
            sdk_backend_version=_sdk_backend_version(),
        )
        if problems:
            raise PluginValidationError(manifest.id, problems)

    @staticmethod
    def _load_manifest(source: PackageManifest | str | Path) -> tuple[PackageManifest, Path | None]:
        if isinstance(source, PackageManifest):
            return source, None
        if isinstance(source, (str, Path)):
            path = Path(source)
            manifest = load_package_manifest(path)
            fallback = path if path.is_dir() else path.parent
            return manifest, fallback
        raise TypeError(f"unsupported plugin source: {type(source).__name__}")

    def _descriptor_from_source(
        self,
        source: PackageManifest | str | Path,
        *,
        module: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> PluginDescriptor:
        manifest, fallback = self._load_manifest(source)
        return PluginDescriptor(
            package_id=manifest.id,
            version=manifest.version,
            path=_manifest_root(manifest, fallback),
            manifest=manifest,
            module=module,
            metadata=dict(metadata or {}),
        )

    def register(
        self,
        source: PackageManifest | str | Path,
        *,
        module: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> PluginStatus:
        """加载并校验清单后登记插件（状态 ``discovered``）；重复 package id fail-fast。"""
        descriptor = self._descriptor_from_source(source, module=module, metadata=metadata)
        self._validate_manifest(descriptor.manifest)
        with self._lock:
            if descriptor.package_id in self._records:
                raise PluginRegistrationError(
                    descriptor.package_id,
                    f"插件 {descriptor.package_id} 已注册（重复 package id）",
                    code="XADM-PKG-201",
                )
            record = PluginRecord(descriptor=descriptor, status=status_from_descriptor(descriptor))
            self._records[descriptor.package_id] = record
            return copy_status(record.status)

    # ------------------------------------------------------------ 回调与通知

    def _create_context(self, descriptor: PluginDescriptor) -> PluginContext:
        return create_plugin_context(
            descriptor.manifest,
            host_container=self._host_container,
            policy=self._permission_policy,
            registry=self._extension_registry,
            sandbox_manager=self._sandbox_manager,
            metadata=descriptor.metadata,
        )

    def _run_callback(
        self,
        context: PluginContext,
        module: types.ModuleType | None,
        name: str,
        *args: Any,
    ) -> Any:
        callback = get_callback(module, name)
        if callback is None:
            return None
        result = context.execute(callback, context, *args)
        if not result.ok:
            raise PluginLoadError(context.package_id, f"回调 {name} 执行失败：{result.error}", stage=name)
        return result.value

    def _safe_callback(self, context: PluginContext | None, module: types.ModuleType | None, name: str) -> str:
        callback = get_callback(module, name)
        if callback is None or context is None:
            return ""
        result = context.execute(callback, context)
        if result.ok:
            return ""
        logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, context.package_id, result.error)
        return f"回调 {name} 失败：{result.error}"

    def _notify(self, record: PluginRecord, action: str, state: PluginState, *, error: str = "") -> dict[str, Any]:
        return notify_lifecycle(self, record, action, state, error=error)

    # ------------------------------------------------------------ 加载 / 启用 / 禁用 / 卸载

    def _stage_module(
        self,
        descriptor: PluginDescriptor,
        *,
        require_module: bool,
    ) -> tuple[types.ModuleType | None, Path | None]:
        policy = sandbox_policy_from_manifest(descriptor.manifest)
        module_file = resolve_module_file(
            descriptor.path,
            package_id=descriptor.package_id,
            backend_apps=descriptor.manifest.backend.apps,
            module=descriptor.module,
        )
        if module_file is None:
            if require_module:
                raise PluginLoadError(descriptor.package_id, "插件入口模块文件不存在", stage="resolve")
            return None, None
        if policy.mode == "subprocess":
            return None, module_file
        module = load_plugin_module(module_file, descriptor.package_id, self._next_generation())
        return module, module_file

    def _teardown(self, record: PluginRecord, *, call_disable: bool, run_callbacks: bool) -> list[str]:
        errors: list[str] = []
        context, module = record.context, record.module
        if context is not None and module is not None and run_callbacks:
            if call_disable:
                message = self._safe_callback(context, module, "on_disable")
                if message:
                    errors.append(message)
            message = self._safe_callback(context, module, "on_unload")
            if message:
                errors.append(message)
        if context is not None:
            errors.extend(context.cleanup())
        if record.status.module_name:
            unload_plugin_module(record.status.module_name)
        record.context = None
        record.module = None
        record.module_file = None
        return errors

    def _mark_failed(self, record: PluginRecord, message: str) -> None:
        current = record.status.state
        record.status.last_error = message
        if current is PluginState.FAILED:
            return
        ensure_transition(record.descriptor.package_id, current, PluginState.FAILED)
        record.status.state = PluginState.FAILED
        self._notify(record, "failed", PluginState.FAILED, error=message)

    def _fail_with_cleanup(self, record: PluginRecord, exc: BaseException) -> str:
        errors = self._teardown(record, call_disable=False, run_callbacks=False)
        message = error_message(exc)
        if errors:
            message = f"{message}；清理错误：{'; '.join(errors)}"
        record.status.module_name = ""
        record.status.module_path = ""
        record.status.loaded_at = ""
        self._mark_failed(record, message)
        return message

    def load(self, package_id: str) -> PluginStatus:
        """加载插件（``discovered`` / ``disabled`` / ``failed`` → ``loaded``）。"""
        with self._lock:
            record = self._require(package_id)
            state = record.status.state
            if state is PluginState.LOADED:
                return copy_status(record.status)
            ensure_transition(package_id, state, PluginState.LOADED)
            if state is PluginState.DISABLED:
                record.status.state = PluginState.LOADED
                record.status.last_error = ""
                self._notify(record, "load", PluginState.LOADED)
                return copy_status(record.status)
            if state is PluginState.FAILED:
                self._teardown(record, call_disable=False, run_callbacks=False)
            try:
                module, module_file = self._stage_module(record.descriptor, require_module=False)
                context = self._create_context(record.descriptor)
                record.context = context
                record.module = module
                record.module_file = module_file
                record.status.module_name = module.__name__ if module is not None else ""
                record.status.module_path = str(module_file) if module_file is not None else ""
                self._run_callback(context, module, "on_load")
            except Exception as exc:  # noqa: BLE001 插件加载失败统一清理并置 failed
                self._fail_with_cleanup(record, exc)
                raise PluginLoadError(package_id, error_message(exc), stage="load") from exc
            record.status.state = PluginState.LOADED
            record.status.loaded_at = _now()
            record.status.last_error = ""
            self._notify(record, "load", PluginState.LOADED)
            return copy_status(record.status)

    def enable(self, package_id: str) -> PluginStatus:
        """启用插件（``loaded`` / ``disabled`` / ``discovered`` → ``enabled``，必要时自动 load）。"""
        with self._lock:
            record = self._require(package_id)
            if record.status.state is PluginState.ENABLED:
                return copy_status(record.status)
            if record.status.state is PluginState.DISCOVERED:
                self.load(package_id)
            state = record.status.state
            ensure_transition(package_id, state, PluginState.ENABLED)
            try:
                context = record.context or self._create_context(record.descriptor)
                record.context = context
                self._run_callback(context, record.module, "register")
                self._run_callback(context, record.module, "on_enable")
            except Exception as exc:  # noqa: BLE001 启用回调失败回滚并置 failed
                self._fail_with_cleanup(record, exc)
                raise PluginLoadError(package_id, error_message(exc), stage="enable") from exc
            record.status.state = PluginState.ENABLED
            record.status.last_error = ""
            self._notify(record, "enable", PluginState.ENABLED)
            return copy_status(record.status)

    def disable(self, package_id: str) -> PluginStatus:
        """禁用插件（``enabled`` → ``disabled``）：隔离回调异常并撤销全部注册。"""
        with self._lock:
            record = self._require(package_id)
            if record.status.state is PluginState.DISABLED:
                return copy_status(record.status)
            ensure_transition(package_id, record.status.state, PluginState.DISABLED)
            errors: list[str] = []
            if record.context is not None:
                message = self._safe_callback(record.context, record.module, "on_disable")
                if message:
                    errors.append(message)
                errors.extend(record.context.cleanup())
            record.status.state = PluginState.DISABLED
            record.status.last_error = "; ".join(errors)
            self._notify(record, "disable", PluginState.DISABLED, error=record.status.last_error)
            return copy_status(record.status)

    def unload(self, package_id: str) -> PluginStatus:
        """卸载插件（``loaded`` / ``enabled`` / ``disabled`` / ``failed`` → ``discovered``）。"""
        with self._lock:
            record = self._require(package_id)
            if record.status.state is PluginState.DISCOVERED:
                return copy_status(record.status)
            ensure_transition(package_id, record.status.state, PluginState.DISCOVERED)
            errors = self._teardown(record, call_disable=False, run_callbacks=True)
            record.status.state = PluginState.DISCOVERED
            record.status.module_name = ""
            record.status.module_path = ""
            record.status.loaded_at = ""
            record.status.last_error = "; ".join(errors)
            self._notify(record, "unload", PluginState.DISCOVERED, error=record.status.last_error)
            return copy_status(record.status)

    def remove(self, package_id: str) -> bool:
        """卸载并移除插件记录（幂等；未注册返回 ``False``）。"""
        with self._lock:
            record = self._records.get(package_id)
            if record is None:
                return False
            if record.status.state is not PluginState.DISCOVERED:
                self.unload(package_id)
            self._records.pop(package_id, None)
            return True

    def unregister(self, package_id: str) -> bool:
        """``remove`` 的别名（卸载后移除记录）。"""
        return self.remove(package_id)

    # ------------------------------------------------------------ 热重载 / 热更新

    def reload(self, package_id: str) -> PluginStatus:
        """热重载插件（重新读取磁盘清单与 ``plugin.py``）；失败保留 / 回滚旧版本运行态。"""
        return reload_plugin(self, package_id)

    def update(
        self,
        package_id: str,
        new_source: PackageManifest | str | Path,
        *,
        module: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> PluginStatus:
        """热更新到新版本 / 新目录；失败回滚旧目录 / 旧版本与状态。"""
        return update_plugin(self, package_id, new_source, module=module, metadata=metadata)

    # ------------------------------------------------------------ 查询与观测

    def get(self, package_id: str) -> PluginStatus | None:
        with self._lock:
            record = self._records.get(package_id)
            return copy_status(record.status) if record is not None else None

    def list_plugins(self) -> list[PluginStatus]:
        with self._lock:
            return [copy_status(self._records[key].status) for key in sorted(self._records)]

    def status_map(self) -> dict[str, PluginStatus]:
        with self._lock:
            return {key: copy_status(self._records[key].status) for key in sorted(self._records)}

    def describe(self, package_id: str) -> dict[str, Any]:
        return describe_plugin(self, package_id)

    def health(self) -> dict[str, Any]:
        return health_snapshot(self)

    def resolve_order(
        self,
        manifests: Iterable[PackageManifest | Mapping[str, Any] | str | Path] | None = None,
        *,
        host_version: str = "",
        sdk_version: str = "",
    ) -> DependencyResolution:
        with self._lock:
            if manifests is None:
                sources: list[PackageManifest | Mapping[str, Any] | str | Path] = [
                    self._records[key].descriptor.manifest for key in sorted(self._records)
                ]
            else:
                sources = list(manifests)
        return resolve_plugin_order(sources, host_version=host_version, sdk_version=sdk_version)

    def register_lifecycle_audit_hook(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> Callable[[dict[str, Any]], None]:
        """登记生命周期转换审计回调（入参为转换载荷拷贝）。"""
        if not callable(callback):
            raise TypeError(f"lifecycle audit hook must be callable, got {type(callback).__name__}")
        with self._lock:
            if callback in self._audit_hooks:
                raise ValueError("lifecycle audit hook already registered（重复登记）")
            self._audit_hooks.append(callback)
        return callback

    def unregister_lifecycle_audit_hook(self, callback: Callable[[dict[str, Any]], None]) -> bool:
        with self._lock:
            if callback in self._audit_hooks:
                self._audit_hooks.remove(callback)
                return True
        return False
