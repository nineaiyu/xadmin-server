#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件热重载 / 热更新实现（由运行时管理器委托调用）.

热更新采用「先暂存新版本、再切换」策略：新清单校验与新模块导入在旧版本仍运行时完成，
任一前置步骤失败都不触碰旧版本；切换前把旧版本全量插件源码固化为快照
（:mod:`lifecycle_snapshot`），子进程模式还会先物化旧快照，使旧版本回调在磁盘被覆盖后
仍按旧源码执行。切换阶段（旧版本回调 / 清理、新版本装配）若失败，则清理新产物并用
**旧源码快照物化出隔离目录重新装配旧版本**（``_rollback``）；回滚也失败才把状态降级
为 ``failed``。整个过程只影响目标插件，其他插件不受影响。
"""

from __future__ import annotations

import types
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import PackageManifest, load_package_manifest
from common.core.plugin.context import PluginContext, sandbox_policy_from_manifest
from common.core.plugin.lifecycle_callbacks import apply_declared_seeds, ensure_subprocess_snapshot
from common.core.plugin.lifecycle_errors import (
    PluginLoadError,
    PluginState,
    error_message,
)
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.lifecycle_models import (
    PluginDescriptor,
    PluginRecord,
    PluginStatus,
    apply_descriptor_status,
    copy_status,
)
from common.core.plugin.lifecycle_snapshot import (
    ModuleSnapshot,
    capture_module_snapshot,
    capture_record_sources,
    load_snapshot_module,
)
from common.core.plugin.lifecycle_snapshot_store import (
    cleanup_snapshot_dir,
    materialize_snapshot,
    snapshot_entry_path,
)
from common.core.plugin.lifecycle_subprocess import (
    ensure_callback_worker,
    exported_callback_names,
    stop_record_worker,
)

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_runtime import PluginRuntimeManager


def ensure_execution_allowed(
    manager: PluginRuntimeManager,
    descriptor: PluginDescriptor,
    *,
    record: PluginRecord | None = None,
) -> None:
    """执行前复核信任 / 隔离 / inprocess 授权；拒绝时抛错并按需清理为 failed."""

    denial = manager._permission_policy.execution_denial(descriptor.manifest)  # noqa: SLF001
    if not denial:
        return
    exc = PluginLoadError(descriptor.package_id, denial, stage="validate")
    if record is not None:
        manager._fail_with_cleanup(record, exc)  # noqa: SLF001
    raise exc


def _descriptor_from_disk(manager: PluginRuntimeManager, descriptor: PluginDescriptor) -> PluginDescriptor:
    manifest = load_package_manifest(descriptor.path)
    if manifest.id != descriptor.package_id:
        raise PluginLoadError(
            descriptor.package_id,
            f"清单 id 与已注册包不一致：{manifest.id}",
            stage="resolve",
        )
    manager._validate_manifest(manifest)  # noqa: SLF001 热更新复用管理器清单校验
    root = manager._manifest_root_for(manifest, descriptor.path)  # noqa: SLF001 热更新保留原目录兜底
    return PluginDescriptor(
        package_id=manifest.id,
        version=manifest.version,
        path=root,
        manifest=manifest,
        module=descriptor.module,
        metadata=descriptor.metadata,
    )


def _activate_old_snapshot(record: PluginRecord) -> None:
    """子进程模式旧版本在磁盘被覆盖后切换到快照目录执行（进程内模块无需处理）。"""

    if record.module is not None:
        return
    snapshot = capture_module_snapshot(record)
    if snapshot is not None:
        ensure_subprocess_snapshot(record, snapshot)


def reload_plugin(manager: PluginRuntimeManager, package_id: str) -> PluginStatus:
    """重新读取磁盘清单与 ``plugin.py``，成功后保留原状态，失败保留 / 回滚旧版本。"""
    with manager._plugin_scope(package_id) as record:  # noqa: SLF001 单插件锁内执行重载，不持全局锁跑回调
        old_state = record.status.state
        try:
            descriptor = _descriptor_from_disk(manager, record.descriptor)
        except Exception as exc:  # noqa: BLE001 清单重读失败保留旧版本并记录错误
            message = error_message(exc)
            _activate_old_snapshot(record)
            record.status.last_error = message
            manager._notify(record, "reload", old_state, error=message)  # noqa: SLF001 生命周期观测入口
            raise PluginLoadError(package_id, message, stage="reload") from exc
        return _hot_swap(manager, record, descriptor, action="reload")


def update_plugin(
    manager: PluginRuntimeManager,
    package_id: str,
    new_source: PackageManifest | str | Path,
    *,
    module: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> PluginStatus:
    """热更新到新版本 / 新目录：校验新清单后切换，失败回滚旧目录 / 旧版本与状态。"""
    with manager._plugin_scope(package_id) as record:  # noqa: SLF001 单插件锁内执行热更新，不持全局锁跑回调
        old_state = record.status.state
        old_descriptor = record.descriptor
        try:
            manifest, fallback = manager._load_manifest(new_source)  # noqa: SLF001 复用清单加载
            if manifest.id != package_id:
                raise PluginLoadError(
                    package_id,
                    f"热更新不允许更改 package id：{manifest.id}",
                    stage="update",
                )
            manager._validate_manifest(manifest)  # noqa: SLF001 热更新复用清单校验
            descriptor = PluginDescriptor(
                package_id=package_id,
                version=manifest.version,
                path=manager._manifest_root_for(manifest, fallback),  # noqa: SLF001 新目录兜底
                manifest=manifest,
                module=module or old_descriptor.module,
                metadata=dict(metadata) if metadata is not None else dict(old_descriptor.metadata),
            )
        except Exception as exc:  # noqa: BLE001 新版本清单校验失败保留旧版本并记录错误
            message = error_message(exc)
            _activate_old_snapshot(record)
            record.status.last_error = message
            manager._notify(record, "update", old_state, error=message)  # noqa: SLF001 生命周期观测入口
            raise PluginLoadError(package_id, message, stage="update") from exc
        return _hot_swap(manager, record, descriptor, action="update")


def _run_assembly_callbacks(
    manager: PluginRuntimeManager,
    record: PluginRecord,
    descriptor: PluginDescriptor,
    context: PluginContext,
    module: types.ModuleType | None,
    module_file: Path | None,
    old_state: PluginState,
) -> None:
    manager._run_callback(  # noqa: SLF001 新版本加载回调
        descriptor, context, module, "on_load", module_file=module_file, record=record
    )
    if old_state is not PluginState.ENABLED:
        return
    manager._run_callback(  # noqa: SLF001 新版本装配回调
        descriptor, context, module, "register", module_file=module_file, record=record
    )
    manager._run_callback(  # noqa: SLF001 新版本启用回调
        descriptor, context, module, "on_enable", module_file=module_file, record=record
    )


def _hot_swap(
    manager: PluginRuntimeManager,
    record: PluginRecord,
    descriptor: PluginDescriptor,
    *,
    action: str,
) -> PluginStatus:
    package_id = record.descriptor.package_id
    old_state = record.status.state
    if old_state is PluginState.DISCOVERED:
        record.descriptor = descriptor
        apply_descriptor_status(record.status, descriptor)
        record.status.last_error = ""
        manager._notify(record, action, PluginState.DISCOVERED)  # noqa: SLF001 生命周期观测入口
        return copy_status(record.status)
    if old_state is PluginState.FAILED:
        record.descriptor = descriptor
        apply_descriptor_status(record.status, descriptor)
        return manager.load(package_id)
    old_descriptor = record.descriptor
    old_module = record.module
    old_module_file = record.module_file
    require_module = old_module is not None or old_module_file is not None
    snapshot = capture_module_snapshot(record)
    if old_module is None and snapshot is not None:
        ensure_subprocess_snapshot(record, snapshot)
        old_module_file = record.module_file
    try:
        new_module, new_module_file = manager._stage_module(descriptor, require_module=require_module)  # noqa: SLF001
        new_snapshot = capture_record_sources(descriptor, new_module_file, new_module)
    except Exception as exc:  # noqa: BLE001 新版本模块导入失败保留旧版本运行态
        message = error_message(exc)
        if old_module is None and snapshot is not None:
            ensure_subprocess_snapshot(record, snapshot)
        record.status.last_error = message
        manager._notify(record, action, old_state, error=message)  # noqa: SLF001 生命周期观测入口
        raise PluginLoadError(package_id, message, stage=action) from exc
    manager._teardown(record, call_disable=old_state is PluginState.ENABLED, run_callbacks=True)  # noqa: SLF001
    try:
        record.module = new_module
        record.module_file = new_module_file
        record.source_snapshot = new_snapshot
        context = manager._create_context(descriptor)  # noqa: SLF001 创建新版本上下文
        record.context = context
        apply_declared_seeds(descriptor, context)
        ensure_callback_worker(record, descriptor, context, new_module_file)  # 启动新版本持久 worker
        _run_assembly_callbacks(manager, record, descriptor, context, new_module, new_module_file, old_state)
    except Exception as exc:  # noqa: BLE001 新版本装配失败清理并回滚旧版本
        message = f"{action} 装配失败：{error_message(exc)}"
        restore_error = _rollback(
            manager,
            record,
            old_descriptor,
            snapshot,
            old_module_file,
            expect_module=require_module,
            state=old_state,
        )
        if restore_error:
            message = f"{message}；旧版本回滚失败：{restore_error}"
            manager._mark_failed(record, message)  # noqa: SLF001 回滚失败降级 failed
        else:
            record.status.last_error = message
            manager._notify(record, action, old_state, error=message)  # noqa: SLF001 生命周期观测入口
        raise PluginLoadError(package_id, message, stage=action) from exc
    record.descriptor = descriptor
    apply_descriptor_status(record.status, descriptor)
    record.status.state = old_state
    record.status.module_name = new_module.__name__ if new_module is not None else ""
    record.status.module_path = str(new_module_file) if new_module_file is not None else ""
    record.status.callbacks = exported_callback_names(descriptor, new_module_file, new_module)
    record.status.loaded_at = manager.now()  # noqa: SLF001 统一时间戳口径
    record.status.last_error = ""
    record.status.restart_count += 1
    manager._notify(record, action, old_state)  # noqa: SLF001 生命周期观测入口
    if old_state is PluginState.DISABLED:
        stop_record_worker(record)
    return copy_status(record.status)


def _discard_runtime_state(record: PluginRecord) -> None:
    """清理记录上失败尝试留下的上下文 / 注册 / 生成模块缓存 / 持久 worker / 快照目录。"""
    stop_record_worker(record, drop=True)
    if record.context is not None:
        record.context.cleanup()
    current = record.module
    if current is not None:
        unload_plugin_module(current.__name__)
    if record.status.module_name:
        unload_plugin_module(record.status.module_name)
    cleanup_snapshot_dir(record.snapshot_dir)
    record.context = None
    record.module = None
    record.module_file = None
    record.snapshot_dir = None
    record.source_snapshot = None


def _rebuild_old_module(
    manager: PluginRuntimeManager,
    record: PluginRecord,
    snapshot: ModuleSnapshot | None,
    *,
    expect_module: bool,
) -> types.ModuleType | None:
    """按源码快照重建全新 generation 模块；无快照且原本有模块时明确失败。"""
    if snapshot is None:
        if expect_module:
            raise PluginLoadError(
                record.descriptor.package_id,
                "旧版本源码快照不可用，无法重建入口模块",
                stage="rollback",
            )
        return None
    return load_snapshot_module(snapshot, manager._next_generation())  # noqa: SLF001 generation 与加载共用管理器计数


def _prepare_subprocess_rollback(
    record: PluginRecord,
    snapshot: ModuleSnapshot | None,
    *,
    expect_module: bool,
) -> tuple[Path | None, Path | None]:
    """子进程模式回滚：把旧源码快照物化到临时目录并返回入口路径与根目录。"""
    if snapshot is None:
        if expect_module:
            raise PluginLoadError(
                record.descriptor.package_id,
                "旧版本源码快照不可用，无法重建入口模块",
                stage="rollback",
            )
        return None, None
    snapshot_dir = materialize_snapshot(snapshot)
    record.snapshot_dir = snapshot_dir
    return snapshot_entry_path(snapshot, snapshot_dir), snapshot_dir


def _rollback(
    manager: PluginRuntimeManager,
    record: PluginRecord,
    descriptor: PluginDescriptor,
    snapshot: ModuleSnapshot | None,
    module_file: Path | None,
    *,
    expect_module: bool,
    state: PluginState,
) -> str:
    """清理失败的新产物并用旧源码快照重新装配旧版本；成功返回空串，失败返回错误描述。"""
    _discard_runtime_state(record)
    ensure_execution_allowed(manager, descriptor, record=record)
    mode = sandbox_policy_from_manifest(descriptor.manifest).mode
    try:
        module: types.ModuleType | None = None
        module_root: Path | None = None
        if mode == "subprocess":
            rebuilt_file, module_root = _prepare_subprocess_rollback(
                record,
                snapshot,
                expect_module=expect_module,
            )
        else:
            rebuilt_file = snapshot.module_file if snapshot is not None else module_file
            module = _rebuild_old_module(manager, record, snapshot, expect_module=expect_module)
        record.module = module
        record.module_file = rebuilt_file
        record.source_snapshot = snapshot
        context = manager._create_context(descriptor)  # noqa: SLF001 旧版本上下文重建
        record.context = context
        apply_declared_seeds(descriptor, context)
        ensure_callback_worker(record, descriptor, context, rebuilt_file, module_root)
        manager._run_callback(
            descriptor,
            context,
            module,
            "on_load",
            module_file=rebuilt_file,
            module_root=module_root,
            record=record,
        )  # noqa: SLF001 旧版本加载回调
        if state is PluginState.ENABLED:
            manager._run_callback(
                descriptor,
                context,
                module,
                "register",
                module_file=rebuilt_file,
                module_root=module_root,
                record=record,
            )  # noqa: SLF001 旧版本装配回调
            manager._run_callback(
                descriptor,
                context,
                module,
                "on_enable",
                module_file=rebuilt_file,
                module_root=module_root,
                record=record,
            )  # noqa: SLF001 旧版本启用回调
    except Exception as exc:  # noqa: BLE001 旧版本回滚失败降级记录错误
        _discard_runtime_state(record)
        record.descriptor = descriptor
        apply_descriptor_status(record.status, descriptor)
        record.status.module_name = ""
        record.status.module_path = ""
        record.status.callbacks = ()
        return error_message(exc)
    record.descriptor = descriptor
    apply_descriptor_status(record.status, descriptor)
    record.status.state = state
    record.status.module_name = module.__name__ if module is not None else ""
    record.status.module_path = str(rebuilt_file) if rebuilt_file is not None else ""
    record.status.callbacks = exported_callback_names(descriptor, rebuilt_file, module)
    record.status.loaded_at = manager.now()  # noqa: SLF001 统一时间戳口径
    if state is PluginState.DISABLED:
        stop_record_worker(record)
    return ""
