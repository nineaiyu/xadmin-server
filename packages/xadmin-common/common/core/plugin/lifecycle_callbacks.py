#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""生命周期回调执行适配：进程内沙箱与子进程硬隔离两条路径的公共入口."""

from __future__ import annotations

import types
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from common.core.plugin.context import PluginContext
from common.core.plugin.lifecycle_errors import PluginLoadError, PluginState
from common.core.plugin.lifecycle_loader import get_callback
from common.core.plugin.lifecycle_snapshot_store import (
    cleanup_snapshot_dir,
    materialize_snapshot,
    snapshot_entry_path,
)
from common.core.plugin.lifecycle_subprocess import (
    DECLARATION_CALLBACKS,
    SUBPROCESS_CALLBACKS,
    apply_declaration_payload,
    build_context_payload,
    defined_subprocess_callbacks,
    effective_module_root,
    ensure_record_worker,
    invoke_lifecycle_callback,
    sync_record_worker,
)
from common.core.plugin.permissions import security_scope
from common.core.plugin.sandbox import SandboxResult
from common.core.plugin.storage import load_declared_seeds
from common.utils import get_logger

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord
    from common.core.plugin.lifecycle_runtime import PluginRuntimeManager
    from common.core.plugin.lifecycle_snapshot import ModuleSnapshot

logger = get_logger(__name__)


def _is_subprocess(descriptor: PluginDescriptor, module: types.ModuleType | None, context: PluginContext) -> bool:
    return context.sandbox_policy.mode == "subprocess" and module is None


def safe_context_cleanup(context: PluginContext) -> list[str]:
    """执行上下文清理并隔离任意异常（清理路径必须继续完成）。"""

    try:
        return context.cleanup()
    except BaseException as exc:  # noqa: BLE001 清理故障隔离：不得阻断 teardown 与状态提交
        logger.warning("插件 %s 上下文清理失败（已隔离）：%r", context.package_id, exc)
        return [f"cleanup: {type(exc).__name__}: {exc}"]


def _execute_cleanup_callback(context: PluginContext, callback: Callable[..., Any]) -> SandboxResult:
    """在权限作用域内以跳过熔断的方式执行清理回调（仍受超时 / 并发 / 异常归一化约束）。"""

    security_context = context.security_context

    def runner() -> Any:
        with security_scope(security_context):
            return callback(context)

    manager = context.sandbox_manager
    with security_scope(security_context):
        cleanup_execute = getattr(manager, "execute_cleanup", None)
        if callable(cleanup_execute):
            return cast(SandboxResult, cleanup_execute(context.package_id, runner, policy=context.sandbox_policy))
        try:
            return manager.execute(context.package_id, runner, policy=context.sandbox_policy, bypass_breaker=True)
        except TypeError:  # 兼容不接受 bypass_breaker 的旧式 / 测试管理器
            return manager.execute(context.package_id, runner, policy=context.sandbox_policy)


def apply_declared_seeds(descriptor: PluginDescriptor, context: PluginContext) -> int:
    """按清单 ``runtime.seeds`` 在插件回调前幂等灌入种子（失败抛 ``ValueError``）。"""

    manifest = descriptor.manifest
    runtime = getattr(manifest, "runtime", None)
    if not getattr(runtime, "seeds", ()):
        return 0
    root = getattr(manifest, "root", None)
    if not isinstance(root, (str, Path)) or str(root) in ("", "."):
        root = descriptor.path
    return load_declared_seeds(
        descriptor.package_id,
        manifest,
        root,
        backend=context.storage.backend,
    )


def _run_persistent_callback(
    record: PluginRecord,
    descriptor: PluginDescriptor,
    context: PluginContext,
    module_file: Path | None,
    module_root: Path | None,
    name: str,
    *,
    record_result: bool = True,
) -> Any:
    """经记录的持久 worker 执行子进程回调；无对应回调返回 ``None``。"""
    if name not in SUBPROCESS_CALLBACKS:
        return None
    if name not in defined_subprocess_callbacks(descriptor.package_id, module_file):
        return None
    root = Path(module_root) if module_root is not None else effective_module_root(record)
    worker = ensure_record_worker(record, descriptor, module_file, root, context.sandbox_policy, context=context)
    if worker is None or name not in worker.callbacks:
        return None
    payload = build_context_payload(descriptor, root=root)
    try:
        result = worker.call(name, [payload], adapt_arity=True)
        if record_result:
            context.sandbox_manager.record_subprocess_result(descriptor.package_id, result)
    finally:
        sync_record_worker(record)
    if not result.ok:
        raise PluginLoadError(descriptor.package_id, f"回调 {name} 执行失败：{result.error}", stage=name)
    if name in DECLARATION_CALLBACKS:
        apply_declaration_payload(record, context, result.value, stage=name)
    return result.value


def run_plugin_callback(
    descriptor: PluginDescriptor,
    module_file: Path | None,
    context: PluginContext,
    module: types.ModuleType | None,
    name: str,
    *args: Any,
    module_root: Path | None = None,
    record: PluginRecord | None = None,
) -> Any:
    """按插件沙箱模式执行回调；失败 / 超时统一转 ``PluginLoadError``。"""

    if _is_subprocess(descriptor, module, context):
        if name not in SUBPROCESS_CALLBACKS:
            return None
        if record is not None:
            try:
                return _run_persistent_callback(record, descriptor, context, module_file, module_root, name)
            except PluginLoadError:
                raise
            except BaseException as exc:  # noqa: BLE001 持久 worker 启动 / 协议异常统一包装为生命周期失败
                raise PluginLoadError(descriptor.package_id, f"回调 {name} 执行失败：{exc}", stage=name) from exc
        try:
            result = invoke_lifecycle_callback(
                sandbox_manager=context.sandbox_manager,
                descriptor=descriptor,
                entry_file=module_file,
                module_root=module_root,
                name=name,
                policy=context.sandbox_policy,
            )
        except BaseException as exc:  # noqa: BLE001 子进程回调协议 / 预检异常统一包装为生命周期失败
            raise PluginLoadError(descriptor.package_id, f"回调 {name} 执行失败：{exc}", stage=name) from exc
        if result is None:
            return None
        if not result.ok:
            raise PluginLoadError(descriptor.package_id, f"回调 {name} 执行失败：{result.error}", stage=name)
        return result.value
    callback = get_callback(module, name)
    if callback is None:
        return None
    result = context.execute(callback, context, *args)
    if not result.ok:
        raise PluginLoadError(descriptor.package_id, f"回调 {name} 执行失败：{result.error}", stage=name)
    return result.value


def safe_plugin_callback(
    descriptor: PluginDescriptor,
    module_file: Path | None,
    context: PluginContext | None,
    module: types.ModuleType | None,
    name: str,
    *,
    module_root: Path | None = None,
    record: PluginRecord | None = None,
) -> str:
    """隔离执行禁用 / 卸载回调；失败返回错误描述（空串表示成功或无回调）。"""

    if context is None:
        return ""
    if _is_subprocess(descriptor, module, context):
        if name not in SUBPROCESS_CALLBACKS:
            return ""
        if record is not None:
            try:
                _run_persistent_callback(
                    record, descriptor, context, module_file, module_root, name, record_result=False
                )
            except PluginLoadError as exc:
                logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, descriptor.package_id, exc)
                return f"回调 {name} 失败：{exc}"
            except BaseException as exc:  # noqa: BLE001 子进程回调异常隔离：卸载 / 禁用继续清理
                logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, descriptor.package_id, exc)
                return f"回调 {name} 失败：{exc}"
            return ""
        try:
            result = invoke_lifecycle_callback(
                sandbox_manager=context.sandbox_manager,
                descriptor=descriptor,
                entry_file=module_file,
                module_root=module_root,
                name=name,
                policy=context.sandbox_policy,
                cleanup=True,
            )
        except BaseException as exc:  # noqa: BLE001 子进程回调异常隔离：卸载 / 禁用继续清理
            logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, descriptor.package_id, exc)
            return f"回调 {name} 失败：{exc}"
        if result is None or result.ok:
            return ""
        logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, descriptor.package_id, result.error)
        return f"回调 {name} 失败：{result.error}"
    callback = get_callback(module, name)
    if callback is None:
        return ""
    try:
        result = _execute_cleanup_callback(context, callback)
    except BaseException as exc:  # noqa: BLE001 清理回调异常隔离：卸载 / 禁用继续清理
        logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, descriptor.package_id, exc)
        return f"回调 {name} 失败：{exc}"
    if result.ok:
        return ""
    logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, descriptor.package_id, result.error)
    return f"回调 {name} 失败：{result.error}"


def ensure_subprocess_snapshot(record: PluginRecord, snapshot: ModuleSnapshot | None) -> bool:
    """子进程模式在磁盘源码被覆盖后让旧版本改由源码快照临时目录执行（失败返回 ``False``）。"""

    if snapshot is None:
        return False
    current_dir = record.snapshot_dir
    current_file = record.module_file
    if current_dir is not None and current_file is not None:
        try:
            if Path(current_file).is_file() and Path(current_file).resolve().is_relative_to(
                Path(current_dir).resolve()
            ):
                return True
        except OSError:
            pass
    try:
        snapshot_dir = materialize_snapshot(snapshot)
    except Exception:  # noqa: BLE001 快照物化失败保留旧记录（不改变原 module_file）
        logger.warning("插件 %s 快照物化失败，保留原路径", record.descriptor.package_id)
        return False
    entry = snapshot_entry_path(snapshot, snapshot_dir)
    previous_dir = record.snapshot_dir
    record.snapshot_dir = snapshot_dir
    record.module_file = entry
    record.status.module_path = str(entry)
    if previous_dir is not None and previous_dir != snapshot_dir:
        cleanup_snapshot_dir(previous_dir)
    return True


def module_root_for_record(record: PluginRecord) -> Path:
    """记录当前版本回调使用的根目录（快照回退时为快照目录）。"""

    return effective_module_root(record)


def _has_activation_callback(record: PluginRecord, name: str) -> bool:
    if record.module is not None:
        return get_callback(record.module, name) is not None
    if record.module_file is None:
        return False
    try:
        return name in defined_subprocess_callbacks(record.descriptor.package_id, record.module_file)
    except PluginLoadError:
        return False


def run_activation_callback(manager: PluginRuntimeManager, package_id: str, name: str) -> bool:
    """在已启用插件的权限作用域与沙箱内执行旁路回调（失败隔离、不改变状态）。"""
    if name not in SUBPROCESS_CALLBACKS:
        return False
    from common.core.plugin.lifecycle_port import LifecycleHostPort

    port = LifecycleHostPort(manager)
    with port.plugin_scope(package_id) as record:
        if record.status.state is not PluginState.ENABLED or record.context is None:
            return False
        try:
            has_callback = _has_activation_callback(record, name)
        except BaseException as exc:  # noqa: BLE001 回调探测异常隔离：不改变已启用状态
            logger.warning("插件回调 %s 探测失败（已隔离）：package=%s error=%s", name, package_id, exc)
            return False
        if not has_callback:
            return False
        try:
            port.run_callback(
                record.descriptor,
                record.context,
                record.module,
                name,
                module_file=record.module_file,
                module_root=module_root_for_record(record),
                record=record,
            )
        except BaseException as exc:  # noqa: BLE001 激活旁路失败隔离：不改变已启用状态
            logger.warning("插件回调 %s 失败（已隔离）：package=%s error=%s", name, package_id, exc)
            port.commit_status(record, last_error=f"回调 {name} 失败：{exc}")
            return False
        return True
