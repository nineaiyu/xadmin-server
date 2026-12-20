#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时管理器（生命周期状态机 / 热加载 / 热卸载 / 热更新）；失败按阶段清理并置 ``failed`` 或回滚旧版本。"""

from __future__ import annotations

import itertools
import threading
import types
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common.core.package import PackageManifest, Problem, load_package_manifest, validate_package_manifest
from common.core.package import host_version as package_host_version
from common.core.plugin.container import ServiceContainer, get_container
from common.core.plugin.context import PluginContext, create_plugin_context, sandbox_policy_from_manifest
from common.core.plugin.contracts_runtime import ensure_manifest_requires_available
from common.core.plugin.extension_points import ExtensionPointRegistry, get_extension_registry
from common.core.plugin.host_services import register_host_services
from common.core.plugin.lifecycle_callbacks import (
    apply_declared_seeds,
    module_root_for_record,
    run_activation_callback,
    run_plugin_callback,
    safe_context_cleanup,
    safe_plugin_callback,
)
from common.core.plugin.lifecycle_errors import (
    PluginLoadError,
    PluginRegistrationError,
    PluginState,
    PluginValidationError,
    ensure_transition,
    error_message,
)
from common.core.plugin.lifecycle_events import LIFECYCLE_EVENT_NAME as LIFECYCLE_EVENT_NAME
from common.core.plugin.lifecycle_events import notify_lifecycle
from common.core.plugin.lifecycle_hotswap import ensure_execution_allowed, reload_plugin, update_plugin
from common.core.plugin.lifecycle_loader import (
    load_plugin_module,
    resolve_module_file,
    unload_plugin_module,
)
from common.core.plugin.lifecycle_locks import PluginLockMixin
from common.core.plugin.lifecycle_models import (
    PluginDescriptor,
    PluginRecord,
    PluginStatus,
    copy_status,
    status_from_descriptor,
)
from common.core.plugin.lifecycle_queries import LifecycleQueryMixin
from common.core.plugin.lifecycle_snapshot import capture_record_sources
from common.core.plugin.lifecycle_snapshot_store import cleanup_snapshot_dir
from common.core.plugin.lifecycle_subprocess import (
    ensure_callback_worker,
    exported_callback_names,
    probe_entry_callbacks,
    stop_record_worker,
)
from common.core.plugin.permissions import PermissionPolicy
from common.core.plugin.sandbox import SandboxManager, discard_sandbox_state, get_sandbox_manager
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT, restore_standard_point


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _manifest_root(manifest: PackageManifest, fallback: Path | None = None) -> Path:
    root = getattr(manifest, "root", None)
    text = str(root) if isinstance(root, (str, Path)) else ""
    return Path(text) if text not in ("", ".") else (fallback if fallback is not None else Path())


class PluginRuntimeManager(PluginLockMixin, LifecycleQueryMixin):
    """线程安全的插件运行时管理器（注册 / 加载 / 启用 / 禁用 / 卸载 / 热重载 / 热更新）。"""

    def __init__(
        self,
        *,
        container: ServiceContainer | None = None,
        extension_registry: ExtensionPointRegistry | None = None,
        sandbox_manager: SandboxManager | None = None,
        permission_policy: PermissionPolicy | None = None,
    ) -> None:
        self._host_container = register_host_services(container or get_container())
        self._extension_registry = extension_registry or get_extension_registry()
        self._sandbox_manager = sandbox_manager or get_sandbox_manager()
        self._permission_policy = permission_policy or PermissionPolicy()
        restore_standard_point(self._extension_registry, LIFECYCLE_HOOK_POINT)
        self._lock = threading.RLock()
        self._plugin_locks: dict[str, Any] = {}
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
        from common.plugin_sdk import PLUGIN_SDK_VERSION

        problems: list[Problem] = validate_package_manifest(
            manifest,
            host_version=package_host_version(),
            sdk_backend_version=PLUGIN_SDK_VERSION,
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
        raise TypeError(f"不支持的插件来源类型：{type(source).__name__}（unsupported plugin source）")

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
            record = PluginRecord(descriptor=descriptor, status=status_from_descriptor(descriptor), manager=self)
            self._records[descriptor.package_id] = record  # record.manager 供 worker 按需重拉复用本管理器单插件锁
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
        descriptor: PluginDescriptor,
        context: PluginContext,
        module: types.ModuleType | None,
        name: str,
        *args: Any,
        module_file: Path | None = None,
        module_root: Path | None = None,
        record: PluginRecord | None = None,
    ) -> Any:
        return run_plugin_callback(
            descriptor,
            module_file,
            context,
            module,
            name,
            *args,
            module_root=module_root,
            record=record,
        )

    def _safe_callback(self, record: PluginRecord, context: PluginContext | None, module: Any, name: str) -> str:
        return safe_plugin_callback(
            record.descriptor,
            record.module_file,
            context,
            module,
            name,
            module_root=module_root_for_record(record),
            record=record,
        )

    def _notify(
        self, record: PluginRecord, action: str, state: PluginState, *, error: str = "", actor: Any = None
    ) -> dict[str, Any]:
        return notify_lifecycle(self, record, action, state, error=error, actor=actor)

    # ------------------------------------------------------------ 加载 / 启用 / 禁用 / 卸载

    def _stage_module(
        self,
        descriptor: PluginDescriptor,
        *,
        require_module: bool,
    ) -> tuple[types.ModuleType | None, Path | None]:
        ensure_execution_allowed(self, descriptor)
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
            probe_entry_callbacks(descriptor.package_id, module_file)
            return None, module_file
        module = load_plugin_module(
            module_file,
            descriptor.package_id,
            self._next_generation(),
            plugin_root=descriptor.path,
        )
        return module, module_file

    def _teardown(self, record: PluginRecord, *, call_disable: bool, run_callbacks: bool) -> list[str]:
        errors: list[str] = []
        context, module = record.context, record.module
        if context is not None and run_callbacks:
            if call_disable:
                message = self._safe_callback(record, context, module, "on_disable")
                if message:
                    errors.append(message)
            message = self._safe_callback(record, context, module, "on_unload")
            if message:
                errors.append(message)
        stop_record_worker(record, drop=True)
        if context is not None:
            errors.extend(safe_context_cleanup(context))
        if record.status.module_name:
            unload_plugin_module(record.status.module_name)
        cleanup_snapshot_dir(record.snapshot_dir)
        record.context = None
        record.module = None
        record.module_file = None
        record.snapshot_dir = None
        record.source_snapshot = None
        record.declared_extensions = {}
        record.declared_capabilities = {}
        record.declared_events = {}
        return errors

    def _mark_failed(self, record: PluginRecord, message: str, *, actor: Any = None) -> None:
        current = record.status.state
        self._commit_status(record, last_error=message)
        if current is PluginState.FAILED:
            return
        ensure_transition(record.descriptor.package_id, current, PluginState.FAILED)
        self._commit_status(record, state=PluginState.FAILED)
        self._notify(record, "failed", PluginState.FAILED, error=message, actor=actor)

    def _fail_with_cleanup(self, record: PluginRecord, exc: BaseException, *, actor: Any = None) -> str:
        errors = self._teardown(record, call_disable=False, run_callbacks=False)
        message = error_message(exc)
        if errors:
            message = f"{message}；清理错误：{'; '.join(errors)}"
        self._commit_status(record, module_name="", module_path="", loaded_at="", callbacks=())
        self._mark_failed(record, message, actor=actor)
        return message

    def load(self, package_id: str, *, actor: Any = None) -> PluginStatus:
        """加载插件（``discovered`` / ``disabled`` / ``failed`` → ``loaded``）。"""
        with self._plugin_scope(package_id) as record:
            state = record.status.state
            if state is PluginState.LOADED:
                return self._copy_status(record)
            ensure_transition(package_id, state, PluginState.LOADED)
            if state is PluginState.DISABLED:
                self._commit_status(record, state=PluginState.LOADED, last_error="")
                self._notify(record, "load", PluginState.LOADED, actor=actor)
                return self._copy_status(record)
            if state is PluginState.FAILED:
                self._teardown(record, call_disable=False, run_callbacks=False)
            ensure_execution_allowed(self, record.descriptor, record=record)
            try:
                module, module_file = self._stage_module(record.descriptor, require_module=False)
                context = self._create_context(record.descriptor)
                record.context = context
                record.module = module
                record.module_file = module_file
                apply_declared_seeds(record.descriptor, context)
                record.source_snapshot = capture_record_sources(record.descriptor, module_file, module)
                callbacks = exported_callback_names(record.descriptor, module_file, module)
                self._commit_status(
                    record,
                    module_name=module.__name__ if module is not None else "",
                    module_path=str(module_file) if module_file is not None else "",
                    callbacks=callbacks,
                )
                ensure_callback_worker(record, record.descriptor, context, module_file)
                self._run_callback(
                    record.descriptor,
                    context,
                    module,
                    "on_load",
                    module_file=module_file,
                    record=record,
                )
            except BaseException as exc:  # noqa: BLE001 插件加载失败（含 SystemExit 等 BaseException）统一清理并置 failed
                self._fail_with_cleanup(record, exc, actor=actor)
                raise PluginLoadError(package_id, error_message(exc), stage="load") from exc
            self._commit_status(record, state=PluginState.LOADED, loaded_at=_now(), last_error="")
            self._notify(record, "load", PluginState.LOADED, actor=actor)
            return self._copy_status(record)

    def enable(self, package_id: str, *, actor: Any = None) -> PluginStatus:
        """启用插件（``loaded`` / ``disabled`` / ``discovered`` → ``enabled``，必要时自动 load）。"""
        with self._plugin_scope(package_id) as record:
            ensure_execution_allowed(self, record.descriptor, record=record)
            if record.status.state is PluginState.ENABLED:
                return self._copy_status(record)
            if record.status.state is PluginState.DISCOVERED:
                self.load(package_id, actor=actor)
            state = record.status.state
            ensure_transition(package_id, state, PluginState.ENABLED)
            try:
                ensure_manifest_requires_available(record.descriptor.manifest)
                context = record.context or self._create_context(record.descriptor)
                record.context = context
                apply_declared_seeds(record.descriptor, context)
                ensure_callback_worker(record, record.descriptor, context, record.module_file)
                self._run_callback(
                    record.descriptor,
                    context,
                    record.module,
                    "register",
                    module_file=record.module_file,
                    record=record,
                )
                self._run_callback(
                    record.descriptor,
                    context,
                    record.module,
                    "on_enable",
                    module_file=record.module_file,
                    module_root=module_root_for_record(record),
                    record=record,
                )
            except BaseException as exc:  # noqa: BLE001 启用回调失败（含 SystemExit 等 BaseException）回滚并置 failed
                self._fail_with_cleanup(record, exc, actor=actor)
                raise PluginLoadError(
                    package_id, error_message(exc), stage="enable", code=getattr(exc, "code", "")
                ) from exc
            self._commit_status(record, state=PluginState.ENABLED, last_error="")
            self._notify(record, "enable", PluginState.ENABLED, actor=actor)
            return self._copy_status(record)

    def disable(self, package_id: str, *, actor: Any = None) -> PluginStatus:
        """禁用插件（``enabled`` → ``disabled``）：隔离回调异常并撤销全部注册。"""
        with self._plugin_scope(package_id) as record:
            if record.status.state is PluginState.DISABLED:
                return self._copy_status(record)
            ensure_transition(package_id, record.status.state, PluginState.DISABLED)
            errors, has_context = [], record.context is not None
            if record.context is not None:
                if message := self._safe_callback(record, record.context, record.module, "on_disable"):
                    errors.append(message)
                errors.extend(safe_context_cleanup(record.context))
            last_error = "; ".join(errors)
            self._commit_status(record, state=PluginState.DISABLED, last_error=last_error)
            self._notify(record, "disable", PluginState.DISABLED, error=last_error, actor=actor)
            stop_record_worker(record)
            if has_context:
                record.context = None  # 清理后置空：下次 enable 新建上下文，计数不跨周期累计
            return self._copy_status(record)

    def activate(self, package_id: str) -> bool:
        """已启用插件旁路激活回调（``on_activate``）；失败隔离且不改变状态。"""
        return run_activation_callback(self, package_id, "on_activate")

    def deactivate(self, package_id: str) -> bool:
        """已启用插件旁路停用回调（``on_deactivate``）；失败隔离且不改变状态。"""
        return run_activation_callback(self, package_id, "on_deactivate")

    def unload(self, package_id: str, *, actor: Any = None) -> PluginStatus:
        """卸载插件（``loaded`` / ``enabled`` / ``disabled`` / ``failed`` → ``discovered``）。"""
        with self._plugin_scope(package_id) as record:
            if record.status.state is PluginState.DISCOVERED:
                return self._copy_status(record)
            ensure_transition(package_id, record.status.state, PluginState.DISCOVERED)
            call_disable = record.status.state is PluginState.ENABLED
            if record.context is None and record.status.state is PluginState.DISABLED:
                record.context = self._create_context(record.descriptor)
            errors = self._teardown(record, call_disable=call_disable, run_callbacks=True)
            last_error = "; ".join(errors)
            self._commit_status(
                record,
                state=PluginState.DISCOVERED,
                module_name="",
                module_path="",
                loaded_at="",
                callbacks=(),
                last_error=last_error,
            )
            self._notify(record, "unload", PluginState.DISCOVERED, error=last_error, actor=actor)
            return self._copy_status(record)

    def remove(self, package_id: str, *, actor: Any = None) -> bool:
        """卸载并移除插件记录（幂等；未注册返回 ``False``）。"""
        with self._lock:
            record = self._records.get(package_id)
            if record is None:
                return False
        with self._plugin_lock_scope(package_id):
            with self._lock:
                if self._records.get(package_id) is not record:
                    return False
            if record.status.state is not PluginState.DISCOVERED:
                self.unload(package_id, actor=actor)
            with self._lock:
                self._records.pop(package_id, None)
            discard_sandbox_state(self._sandbox_manager, package_id)
            return True

    def unregister(self, package_id: str) -> bool:
        """``remove`` 的别名（卸载后移除记录）。"""
        return self.remove(package_id)

    # ------------------------------------------------------------ 热重载 / 热更新

    def reload(self, package_id: str, *, actor: Any = None) -> PluginStatus:
        """热重载插件（重新读取磁盘清单与 ``plugin.py``）；失败保留 / 回滚旧版本运行态。"""
        return reload_plugin(self, package_id, actor=actor)

    def update(
        self,
        package_id: str,
        new_source: PackageManifest | str | Path,
        *,
        module: str = "",
        metadata: Mapping[str, Any] | None = None,
        actor: Any = None,
    ) -> PluginStatus:
        """热更新到新版本 / 新目录；失败回滚旧目录 / 旧版本与状态。"""
        return update_plugin(self, package_id, new_source, module=module, metadata=metadata, actor=actor)

    # ------------------------------------------------------------ 查询与观测（见 LifecycleQueryMixin）
