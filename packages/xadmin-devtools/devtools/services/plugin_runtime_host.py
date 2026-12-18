#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""进程内运行时插件托管宿主（发现 / 同步 / 启停 / 热重载 / 归档安装 / 文件轮询）.

以 :class:`common.core.plugin.lifecycle.PluginRuntimeManager` 为基础，把一个目录下的
运行时插件（每个子目录含 ``xadmin.json`` + 可选 ``plugin.py``）托管进当前进程：

- **根目录**：环境变量 ``XADMIN_PLUGIN_RUNTIME_DIR``，否则 ``<PROJECT_DIR>/plugins_runtime``；
- **状态文件** ``<root>/.runtime-state.json``：只保存启用意图 ``{"enabled": [...]}``，
  原子写、损坏回退空、未知 id 保留不删；
- **依赖顺序**：``discover()`` 用 ``resolve_plugin_order`` 求拓扑序，缺依赖 / 环 /
  不兼容只记问题不抛异常；
- **启停与热更新**：``sync()`` 把发现插件按序注册进管理器，按状态启用 / 停用，
  卸载磁盘上已删除的插件；``reload()`` / ``reload_changed()`` 走管理器热重载；
- **归档安装**：``install_archive()`` / ``upgrade_archive()`` 复用 ``.xadminpkg`` 校验与
  安全解包，落盘到 ``<root>/<package_id>/``，保留启用状态；旧版本保留在
  ``<root>/.history/<package_id>/``，``rollback()`` 可一键恢复上一版本；
- **文件轮询**：``start_watcher(interval, jitter_ratio=None)`` 后台 daemon 线程轮询插件文件与
  状态文件变化，变化时 ``reload_changed()``；抖动比例缺省读
  ``XADMIN_PLUGIN_RUNTIME_WATCH_JITTER``（默认 ±10%，0 关闭）错开多进程扫描时刻；
  ``stop_watcher()`` 以 Event 及时退出并 join；运行统计通过 ``watch_stats()`` /
  ``health()["watcher"]`` 读取（``start_watcher`` 时清零）。

职责按域拆分到同目录 mixin 模块：``plugin_runtime_query``（列表 / 状态 / 健康）、
``plugin_runtime_ops``（启用 / 禁用 / 重载 / 回滚）、``plugin_runtime_archive``（安装 / 升级）、
``plugin_runtime_watch``（变化检测 / 轮询线程）；单例与 Django 启动接入在
``plugin_runtime_startup``（本模块再导出）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, cast

from common.core.package import PackageManifest, Problem
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.core.plugin.permissions import PermissionPolicy
from common.utils import get_logger
from devtools.services.plugin_control_plane import sync_installations
from devtools.services.plugin_runtime_activation import RuntimeActivationMixin
from devtools.services.plugin_runtime_archive import RuntimeArchiveMixin
from devtools.services.plugin_runtime_artifacts import RuntimeArtifactsMixin
from devtools.services.plugin_runtime_control import (
    _db_unavailable_reason,
    ensure_file_state_imported,
    resolve_state_backend,
)
from devtools.services.plugin_runtime_discovery import RuntimeDiscoveryMixin
from devtools.services.plugin_runtime_integrity import RuntimeIntegrityMixin
from devtools.services.plugin_runtime_ops import RuntimeOpsMixin
from devtools.services.plugin_runtime_query import RuntimeQueryMixin
from devtools.services.plugin_runtime_startup import (
    get_runtime_host as get_runtime_host,
)
from devtools.services.plugin_runtime_startup import (
    maybe_start_runtime_watch as maybe_start_runtime_watch,
)
from devtools.services.plugin_runtime_startup import (
    reset_runtime_host as reset_runtime_host,
)
from devtools.services.plugin_runtime_startup import (
    watch_enabled as watch_enabled,
)
from devtools.services.plugin_runtime_store import (
    BACKEND_DB,
    BACKEND_FILE,
    default_runtime_root,
    problem_dict,
    read_state,
    safe_problem,
)
from devtools.services.plugin_runtime_store import (
    RUNTIME_DIR_ENV as RUNTIME_DIR_ENV,
)
from devtools.services.plugin_runtime_store import (
    WATCH_ENV as WATCH_ENV,
)
from devtools.services.plugin_runtime_watch import RuntimeWatchMixin, new_watch_stats
from devtools.services.plugin_trust_policy import default_runtime_manager

logger = get_logger(__name__)

#: 阻止插件进入 sync 的依赖 / 兼容问题码（缺失依赖、环、宿主或 SDK 不兼容、声明非法等）
_BLOCKING_CODES = frozenset(
    {
        "XADM-PKG-103",
        "XADM-PKG-201",
        "XADM-PKG-202",
        "XADM-PKG-203",
        "XADM-PKG-206",
        "XADM-PKG-207",
    }
)
#: 启动期轮询默认间隔（秒）
DEFAULT_WATCH_INTERVAL = 1.0


def _same_path(raw: str, path: Path) -> bool:
    try:
        return Path(raw).resolve() == path.resolve()
    except OSError:
        return raw == str(path)


def _dedupe_problems(problems: list[Problem]) -> list[Problem]:
    seen: set[tuple[str, str, str, str, str]] = set()
    result: list[Problem] = []
    for item in problems:
        key = (item.code, item.message, item.package, item.module, item.path)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


class RuntimePluginHost(
    RuntimeActivationMixin,
    RuntimeDiscoveryMixin,
    RuntimeQueryMixin,
    RuntimeOpsMixin,
    RuntimeArchiveMixin,
    RuntimeArtifactsMixin,
    RuntimeIntegrityMixin,
    RuntimeWatchMixin,
):
    """线程安全的运行时插件托管宿主（可注入 ``root`` / ``manager`` / ``policy``）。"""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        manager: PluginRuntimeManager | None = None,
        policy: PermissionPolicy | None = None,
        state_backend: str = BACKEND_FILE,
    ) -> None:
        base = Path(root).expanduser() if root is not None else default_runtime_root()
        self._root = base.resolve() if base.exists() else base
        self.state_backend = resolve_state_backend(state_backend)
        if manager is not None:
            self._manager = manager
        elif policy is not None:
            self._manager = PluginRuntimeManager(permission_policy=policy)
        else:
            # 同一运行时根 / 状态后端复用管理器（与既有全局管理器语义一致，
            # 避免同一进程重建 host 时重复加载插件模块）；严格策略在首次创建时固化。
            self._manager = default_runtime_manager(str(self._root), self.state_backend)
        self._register_audit_hooks()
        self._activated_ids: set[str] = set()
        self._activation_checked: dict[str, int] = {}
        self._installation_tracking: bool | None = None
        self._lock = threading.RLock()
        self._applied_generation = 0
        self._applied_permission_generations: dict[str, int] = {}
        self._force_integrity_promote: set[str] = set()
        self._manifests: dict[str, PackageManifest] = {}
        self._manifest_errors: list[Problem] = []
        self._resolution_problems: list[Problem] = []
        self._sync_problems: list[Problem] = []
        self._order: tuple[str, ...] = ()
        self._snapshot: dict[str, Any] | None = None
        self._watcher: Any = None
        self._watch_stats: dict[str, Any] = new_watch_stats()
        self._state_import: dict[str, Any] = {
            "migrated": False,
            "state_imported": True,
            "enabled": [],
            "generation": None,
        }

    def _register_audit_hooks(self) -> None:
        """向本宿主专属管理器登记生命周期审计回调（幂等；失败仅告警）。"""

        try:
            from devtools.services.plugin_audit import register_plugin_audit_hooks

            register_plugin_audit_hooks(self._manager)
        except Exception:  # noqa: BLE001 审计接线失败不得阻断宿主构造与同步
            logger.warning("登记运行时插件生命周期审计回调失败（已忽略）", exc_info=True)

    # ------------------------------------------------------------ 只读属性

    @property
    def root(self) -> Path:
        return self._root

    @property
    def manager(self) -> PluginRuntimeManager:
        return cast(PluginRuntimeManager, self._manager)

    @property
    def manifests(self) -> dict[str, PackageManifest]:
        return dict(self._manifests)

    @property
    def order(self) -> tuple[str, ...]:
        return self._order

    @property
    def errors(self) -> list[Problem]:
        return list(self._manifest_errors)

    @property
    def problems(self) -> list[Problem]:
        return _dedupe_problems([*self._manifest_errors, *self._resolution_problems, *self._sync_problems])

    @property
    def applied_generation(self) -> int:
        """最近一次成功 ``sync()`` 应用的控制面代次（文件后端恒为 0）。"""

        return self._applied_generation

    def _enabled_ids_locked(self) -> set[str]:
        """按状态后端读取启用插件 id 集合（DB 后端单次批量查询，避免逐插件查询）。"""

        if self.state_backend == BACKEND_DB:
            from devtools.services.plugin_runtime_control import db_enabled_map

            return {package_id for package_id, enabled in db_enabled_map().items() if enabled}
        return set(read_state(self._root)["enabled"])

    def _permission_generations_locked(self) -> dict[str, int]:
        """读取各包最新权限代次（仅 DB 后端；失败按空映射处理，不影响同步）."""

        if self.state_backend != BACKEND_DB:
            return {}
        from devtools.services.plugin_runtime_control import db_permission_generations

        try:
            return db_permission_generations()
        except Exception as exc:  # noqa: BLE001 权限代次读取失败时本轮不触发授权重载
            logger.warning("读取插件权限代次失败（本轮跳过授权重载）：%s", str(exc))
            return {}

    def _read_state_payload_locked(self) -> tuple[dict[str, Any], int]:
        """按状态后端读取启用意图与代次（DB 后端先迁移文件状态再批量读取代次与启用映射）。"""

        if self.state_backend == BACKEND_DB:
            from devtools.services.plugin_runtime_control import (
                db_activation_generations,
                db_enabled_map,
                db_generation,
            )

            self._state_import = ensure_file_state_imported(self._root)
            generation = db_generation()
            enabled = sorted(package_id for package_id, flag in db_enabled_map().items() if flag)
            return {"enabled": enabled, "activation_generations": db_activation_generations()}, generation
        return {"enabled": read_state(self._root)["enabled"], "activation_generations": {}}, 0

    # ------------------------------------------------------------ 发现

    # ------------------------------------------------------------ 同步

    def _blocking_problems(self, package_id: str) -> list[Problem]:
        return [
            item for item in self._resolution_problems if item.package == package_id and item.code in _BLOCKING_CODES
        ]

    def _deactivate_locked(self, package_id: str) -> None:
        status = self._manager.get(package_id)
        was_enabled = status is not None and status.state is PluginState.ENABLED
        self._release_activation_locked(package_id)
        if was_enabled:
            self._reset_activation_best_effort(package_id)
        if status is None:
            return
        state = status.state
        if state is PluginState.ENABLED:
            self._manager.disable(package_id)
            status = self._manager.get(package_id)
            state = status.state if status is not None else state
        if state in (PluginState.LOADED, PluginState.DISABLED, PluginState.FAILED):
            self._manager.unload(package_id)

    def _sync_plugin_locked(self, package_id: str, manifest: PackageManifest, *, enabled: bool) -> None:
        status = self._manager.get(package_id)
        if status is None:
            self._manager.register(manifest, metadata={"runtime_root": str(self._root)})
        elif status.version != manifest.version or not _same_path(status.path, manifest.root):
            self._manager.update(package_id, manifest)
        status = self._manager.get(package_id)
        if not enabled:
            self._deactivate_locked(package_id)
            return
        state = status.state if status is not None else PluginState.DISCOVERED
        if state is PluginState.ENABLED:
            return
        if state is PluginState.FAILED:
            self._manager.load(package_id)
        self._manager.enable(package_id)

    def _reconcile_tracking_locked(self) -> None:
        """收敛进程内激活 / 权限代次跟踪：只保留仍在清单且实际处于 ENABLED 的包."""

        for package_id in list(self._applied_permission_generations):
            if package_id not in self._manifests:
                self._applied_permission_generations.pop(package_id, None)
        for package_id in list(self._activation_checked):
            status = self._manager.get(package_id)
            if package_id not in self._manifests or status is None or status.state is not PluginState.ENABLED:
                self._activation_checked.pop(package_id, None)
        for package_id in list(self._activated_ids):
            status = self._manager.get(package_id)
            if package_id not in self._manifests or status is None or status.state is not PluginState.ENABLED:
                self._activated_ids.discard(package_id)

    def _remove_missing_locked(self) -> list[str]:
        removed: list[str] = []
        for package_id in sorted(self._manager.status_map()):
            if package_id in self._manifests:
                continue
            self._release_activation_locked(package_id)
            self._reset_activation_best_effort(package_id)
            try:
                self._manager.remove(package_id)
                removed.append(package_id)
                self._cleanup_removed_plugin_artifacts_locked(package_id)
            except Exception as exc:  # noqa: BLE001 移除已删除插件失败隔离，继续其余插件
                self._sync_problems.append(safe_problem(package_id, exc))
                self._record_watch_failure(f"remove {package_id}: {exc}")
        return removed

    def _sync_installations_locked(self, enabled_ids: set[str], generation: int) -> None:
        """按控制面对账结果回写已有安装记录的启用态 / 代次 / 错误（仅存在安装记录时）。"""

        if self._installation_tracking is None:
            self._installation_tracking = self.state_backend == BACKEND_DB or not _db_unavailable_reason()
        if not self._installation_tracking:
            return
        try:
            errors = {str(item.get("id") or ""): str(item.get("error") or "") for item in self._list_plugins_locked()}
            sync_installations(
                enabled_ids,
                generation,
                errors,
                root=str(self._root),
                known_ids=set(self._manifests),
            )
        except Exception as exc:  # noqa: BLE001 安装记录同步失败仅告警
            logger.warning("同步安装记录状态失败（已忽略）：%s", str(exc))

    def _deactivate_permission_denial_locked(self, package_id: str) -> None:
        """权限变化重载被执行门禁拒绝后停用插件，并把失败态落在管理器中以便观测."""

        try:
            self._deactivate_locked(package_id)
            status = self._manager.get(package_id)
            if status is not None and status.state is PluginState.DISCOVERED:
                try:
                    # 走一次受门禁保护的加载（必被拒绝），让管理器把状态从 discovered 置为 failed。
                    self._manager.load(package_id)
                except Exception:  # noqa: BLE001 预期拒绝；错误由调用方记录
                    pass
        except Exception as exc:  # noqa: BLE001 停用失败隔离，继续其余插件
            logger.warning("撤销执行授权后停用插件失败：package=%s error=%s", package_id, str(exc))
            self._record_watch_failure(f"deactivate denied {package_id}: {exc}")

    def _sync_payload_locked(self, removed: list[str]) -> dict[str, Any]:
        plugins = self._list_plugins_locked()
        all_problems = self.problems
        return {
            "ok": not all_problems and not any(item["error"] for item in plugins),
            "root": str(self._root),
            "order": list(self._order),
            "plugins": plugins,
            "problems": [problem_dict(item) for item in all_problems],
            "removed": list(removed),
            "state_backend": self.state_backend,
            "generation": self._applied_generation,
            "state_imported": bool(self._state_import.get("state_imported", True)),
            "migrated_from_file": bool(self._state_import.get("migrated", False)),
        }

    def sync(self) -> dict[str, Any]:
        """按依赖顺序对账管理器与状态后端，返回 JSON 友好摘要（含 ``generation``）。

        归档安装包在加载前复核本地目录完整性（strict 不通过则停用并跳过加载）；
        授权 / 撤销只提升按包的权限代次：仅对权限代次变化且已启用的包执行热重载，
        不递增激活代次、不重复执行 ``on_activate``，也不全量重载无关包。
        """

        with self._lock:
            self._sync_problems = []
            self._ensure_remote_artifacts_locked()
            self._discover_locked()
            state, generation = self._read_state_payload_locked()
            enabled_ids = set(state["enabled"])
            activation_generations = state.get("activation_generations") or {}
            permission_generations = self._permission_generations_locked()
            integrity_reports = self._integrity_reports_locked()
            removed = self._remove_missing_locked()
            to_activate: list[tuple[str, int]] = []
            reloaded: list[str] = []
            for package_id in self._order:
                manifest = self._manifests.get(package_id)
                if manifest is None:
                    continue
                permission_generation = int(permission_generations.get(package_id, 0))
                previous_permission = self._applied_permission_generations.get(package_id)
                permission_dirty = previous_permission is not None and permission_generation != previous_permission
                if self._blocking_problems(package_id):
                    try:
                        self._deactivate_locked(package_id)
                    except Exception as exc:  # noqa: BLE001 依赖不满足时停用失败隔离，继续其余插件
                        logger.warning("停用存在依赖问题的运行时插件失败：%s error=%s", package_id, str(exc))
                        self._record_watch_failure(f"deactivate {package_id}: {exc}")
                    self._applied_permission_generations[package_id] = permission_generation
                    continue
                if not self._apply_integrity_locked(
                    package_id,
                    integrity_reports.get(package_id),
                    enabled=package_id in enabled_ids,
                    force_promote=package_id in self._force_integrity_promote,
                ):
                    self._applied_permission_generations[package_id] = permission_generation
                    continue
                existing_status = self._manager.get(package_id)
                was_enabled = existing_status is not None and existing_status.state is PluginState.ENABLED
                try:
                    self._sync_plugin_locked(package_id, manifest, enabled=package_id in enabled_ids)
                except Exception as exc:  # noqa: BLE001 单个插件同步失败隔离，不影响其他插件
                    logger.warning("运行时插件同步失败（已隔离）：package=%s error=%s", package_id, str(exc))
                    self._sync_problems.append(safe_problem(package_id, exc))
                    self._record_watch_failure(f"sync {package_id}: {exc}")
                    self._applied_permission_generations[package_id] = permission_generation
                    continue
                if permission_dirty and package_id in enabled_ids and was_enabled:
                    try:
                        self._manager.reload(package_id)
                        reloaded.append(package_id)
                    except Exception as exc:  # noqa: BLE001 权限变化重载失败隔离，继续其余插件
                        logger.warning(
                            "权限代次变化后重载插件失败（已隔离）：package=%s error=%s", package_id, str(exc)
                        )
                        self._sync_problems.append(safe_problem(package_id, exc))
                        self._record_watch_failure(f"reload {package_id}: {exc}")
                        try:
                            denied = self._manager.permission_policy.execution_denial(manifest) is not None
                        except Exception:  # noqa: BLE001 门禁复核失败按普通重载失败处理
                            denied = False
                        if denied:
                            self._deactivate_permission_denial_locked(package_id)
                self._applied_permission_generations[package_id] = permission_generation
                status = self._manager.get(package_id)
                if package_id in enabled_ids and status is not None and status.state is PluginState.ENABLED:
                    to_activate.append((package_id, int(activation_generations.get(package_id, 0))))
            self._reconcile_tracking_locked()
            activated: list[str] = []
            for package_id, activation_generation in to_activate:
                try:
                    if self._activate_plugin_locked(package_id, activation_generation):
                        activated.append(package_id)
                except Exception as exc:  # noqa: BLE001 单个激活失败隔离，不影响已启用状态
                    logger.warning("运行时插件激活失败（已隔离）：package=%s error=%s", package_id, str(exc))
                    self._sync_problems.append(safe_problem(package_id, exc))
            self._sync_installations_locked(enabled_ids, generation)
            payload = self._sync_payload_locked(removed)
            payload["generation"] = generation
            payload["permission_generations"] = {
                package_id: int(permission_generations.get(package_id, 0)) for package_id in self._order
            }
            payload["activated"] = activated
            payload["reloaded"] = reloaded
            self._applied_generation = generation
            self._watch_stats["syncs"] = int(self._watch_stats["syncs"]) + 1
            return payload


__all__ = [
    "DEFAULT_WATCH_INTERVAL",
    "RUNTIME_DIR_ENV",
    "WATCH_ENV",
    "RuntimePluginHost",
    "get_runtime_host",
    "maybe_start_runtime_watch",
    "reset_runtime_host",
    "watch_enabled",
]
