#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""生命周期协作者的显式内部端口：集中封装对 ``PluginRuntimeManager`` 私有成员的访问.

模块拆分后（``lifecycle_hotswap`` 等协作者）需要复用管理器的锁作用域、清单校验、回调执行、
模块暂存与状态提交等内部能力；本模块把这些调用收拢为一组窄接口，避免协作模块里散落
``# noqa: SLF001`` 与隐式契约，也便于替换 / 测试桩。

仅本模块允许访问 ``PluginRuntimeManager`` 的私有成员（集中标注 ``SLF001``）。
"""

from __future__ import annotations

import types
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from common.core.package import PackageManifest
from common.core.plugin.permissions import PermissionPolicy

if TYPE_CHECKING:
    from common.core.plugin.context import PluginContext
    from common.core.plugin.lifecycle_errors import PluginState
    from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord


class LifecycleHostManager(Protocol):
    """端口依赖的管理器内部能力显式契约（由 ``PluginRuntimeManager`` 实现）。"""

    @property
    def permission_policy(self) -> PermissionPolicy: ...

    @property
    def _lock(self) -> Any: ...

    @property
    def _records(self) -> dict[str, PluginRecord]: ...

    @property
    def _last_transition(self) -> dict[str, Any] | None: ...

    @_last_transition.setter
    def _last_transition(self, value: dict[str, Any] | None) -> None: ...

    @property
    def _audit_hooks(self) -> list[Any]: ...

    def _plugin_scope(self, package_id: str) -> AbstractContextManager[PluginRecord]: ...

    def _validate_manifest(self, manifest: PackageManifest) -> None: ...

    def _manifest_root_for(self, manifest: PackageManifest, fallback: Path | None = None) -> Path: ...

    def _load_manifest(self, source: PackageManifest | str | Path) -> tuple[PackageManifest, Path | None]: ...

    def _next_generation(self) -> int: ...

    def _notify(
        self, record: PluginRecord, action: str, state: PluginState, *, error: str = "", actor: Any = None
    ) -> dict[str, Any]: ...

    def _run_callback(
        self,
        descriptor: PluginDescriptor,
        context: PluginContext,
        module: Any,
        name: str,
        *args: Any,
        module_file: Path | None = None,
        module_root: Path | None = None,
        record: PluginRecord | None = None,
    ) -> Any: ...

    def _stage_module(self, descriptor: PluginDescriptor, *, require_module: bool) -> tuple[Any, Path | None]: ...

    def _teardown(self, record: PluginRecord, *, call_disable: bool, run_callbacks: bool) -> list[str]: ...

    def _create_context(self, descriptor: PluginDescriptor) -> PluginContext: ...

    def _commit_status(self, record: PluginRecord, **changes: Any) -> None: ...

    def _mark_failed(self, record: PluginRecord, message: str, *, actor: Any = None) -> None: ...

    def _fail_with_cleanup(self, record: PluginRecord, exc: BaseException, *, actor: Any = None) -> str: ...

    def now(self) -> str: ...

    def _require(self, package_id: str) -> PluginRecord: ...


class LifecycleHostPort:
    """热重载 / 热更新等生命周期协作者访问运行时管理器的显式内部端口。"""

    __slots__ = ("_manager",)

    def __init__(self, manager: LifecycleHostManager) -> None:
        self._manager = manager

    # --------------------------------------------------------------- 锁与清单

    def plugin_scope(self, package_id: str) -> AbstractContextManager[PluginRecord]:
        """单插件串行锁内的记录作用域（与 ``load`` / ``enable`` 等操作持有同一把锁）。"""
        return self._manager._plugin_scope(package_id)  # noqa: SLF001 集中端口封装管理器内部锁作用域

    def execution_denial(self, manifest: PackageManifest) -> str | None:
        """复核信任 / 隔离 / inprocess 授权（空 / None = 允许）。"""
        return self._manager.permission_policy.execution_denial(manifest)

    def validate_manifest(self, manifest: PackageManifest) -> None:
        """复用管理器的清单校验（非法时抛 ``PluginValidationError``）。"""
        self._manager._validate_manifest(manifest)  # noqa: SLF001 集中端口封装管理器清单校验

    def manifest_root_for(self, manifest: PackageManifest, fallback: Path | None = None) -> Path:
        """清单根目录（清单未带根时回退 ``fallback``，与管理器同一推导）。"""
        return self._manager._manifest_root_for(manifest, fallback)  # noqa: SLF001 集中端口封装清单根推导

    def load_manifest(self, source: PackageManifest | str | Path) -> tuple[PackageManifest, Path | None]:
        """从清单对象 / 路径加载清单与目录兜底（与管理器注册路径同源）。"""
        return self._manager._load_manifest(source)  # noqa: SLF001 集中端口封装清单加载

    def next_generation(self) -> int:
        """取下一个模块代号（generation 与加载共用管理器计数）。"""
        return self._manager._next_generation()  # noqa: SLF001 集中端口封装代号计数

    # ------------------------------------------------------------- 回调与状态

    def notify(
        self,
        record: PluginRecord,
        action: str,
        state: PluginState,
        *,
        error: str = "",
        actor: Any = None,
    ) -> dict[str, Any]:
        """生命周期观测入口（钩子 / 事件 / 审计广播的单一入口）。"""
        return self._manager._notify(record, action, state, error=error, actor=actor)  # noqa: SLF001 集中端口封装观测入口

    def run_callback(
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
        """在插件权限作用域与沙箱内执行生命周期回调。"""
        return self._manager._run_callback(  # noqa: SLF001 集中端口封装回调执行（权限作用域 + 沙箱）
            descriptor,
            context,
            module,
            name,
            *args,
            module_file=module_file,
            module_root=module_root,
            record=record,
        )

    def stage_module(
        self,
        descriptor: PluginDescriptor,
        *,
        require_module: bool,
    ) -> tuple[types.ModuleType | None, Path | None]:
        """执行前复核后暂存新版本模块（子进程模式仅探测入口文件）。"""
        return self._manager._stage_module(descriptor, require_module=require_module)  # noqa: SLF001 集中端口封装模块暂存

    def teardown(self, record: PluginRecord, *, call_disable: bool, run_callbacks: bool) -> list[str]:
        """清理记录运行态（按需调用 on_disable / on_unload 与上下文清理）。"""
        return self._manager._teardown(record, call_disable=call_disable, run_callbacks=run_callbacks)  # noqa: SLF001 集中端口封装清理

    def create_context(self, descriptor: PluginDescriptor) -> PluginContext:
        """按清单创建插件上下文（新版本装配 / 旧版本回滚共用）。"""
        return self._manager._create_context(descriptor)  # noqa: SLF001 集中端口封装上下文创建

    def commit_status(self, record: PluginRecord, **changes: Any) -> None:
        """短持全局锁提交状态字段（与查询侧互斥）。"""
        self._manager._commit_status(record, **changes)  # noqa: SLF001 集中端口封装状态提交

    def mark_failed(self, record: PluginRecord, message: str, *, actor: Any = None) -> None:
        """置失败态并记录错误（含状态迁移校验与观测通知）。"""
        self._manager._mark_failed(record, message, actor=actor)  # noqa: SLF001 集中端口封装失败降级

    def fail_with_cleanup(self, record: PluginRecord, exc: BaseException) -> str:
        """清理失败现场并置失败态，返回拼接后的错误描述。"""
        return self._manager._fail_with_cleanup(record, exc)  # noqa: SLF001 集中端口封装失败清理

    def now(self) -> str:
        """统一时间戳口径（UTC ISO 8601，与管理器状态记录一致）。"""
        return self._manager.now()

    # --------------------------------------------------------------- 只读观测

    def record_transition(self, payload: dict[str, Any]) -> list[Any]:
        """短持全局锁记录最近转换并返回审计回调快照（广播在锁外执行）。"""
        with self._manager._lock:  # noqa: SLF001 集中端口封装观测快照更新
            self._manager._last_transition = dict(payload)  # noqa: SLF001 集中端口封装观测快照更新
            return list(self._manager._audit_hooks)  # noqa: SLF001 集中端口封装审计回调快照

    def observation_lock(self) -> AbstractContextManager[Any]:
        """只读观测与状态迁移共用的管理器可重入锁。"""
        return cast(AbstractContextManager[Any], self._manager._lock)  # noqa: SLF001 集中端口封装观测锁

    def require_record(self, package_id: str) -> PluginRecord:
        """按包 id 取记录（不存在时抛管理器统一异常）。"""
        return self._manager._require(package_id)  # noqa: SLF001 集中端口封装记录查询

    def get_record(self, package_id: str) -> PluginRecord | None:
        """按包 id 取记录引用（不存在返回 ``None``，短持全局锁；只读观测）。

        调用方不得在持有全局锁时执行插件回调或生命周期通知。
        """
        with self._manager._lock:  # noqa: SLF001 集中端口封装记录查询
            return self._manager._records.get(package_id)  # noqa: SLF001 集中端口封装记录查询

    def record_snapshots(self) -> list[PluginRecord]:
        """按包 id 排序返回全部记录引用（调用方需持观测锁）。"""
        return [self._manager._records[key] for key in sorted(self._manager._records)]  # noqa: SLF001 集中端口封装记录快照

    def last_transition(self) -> dict[str, Any] | None:
        """最近一次生命周期转换载荷副本（调用方需持观测锁）。"""
        value = self._manager._last_transition  # noqa: SLF001 集中端口封装观测快照读取
        return dict(value) if value is not None else None
