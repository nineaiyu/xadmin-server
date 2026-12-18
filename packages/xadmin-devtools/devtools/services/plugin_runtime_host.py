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

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.core.plugin.dependencies import resolve_plugin_order
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.core.plugin.permissions import PermissionPolicy
from common.plugin_sdk import PLUGIN_SDK_VERSION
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

    def _read_state_payload_locked(self) -> tuple[dict[str, Any], int]:
        """按状态后端读取启用意图与代次（DB 后端先迁移文件状态再批量读取代次与启用映射）。"""

        if self.state_backend == BACKEND_DB:
            from devtools.services.plugin_runtime_control import db_enabled_map, db_generation

            self._state_import = ensure_file_state_imported(self._root)
            generation = db_generation()
            enabled = sorted(package_id for package_id, flag in db_enabled_map().items() if flag)
            return {"enabled": enabled}, generation
        return read_state(self._root), 0

    # ------------------------------------------------------------ 发现

    def _load_dir_manifest(self, entry: Path, collected: list[PackageManifest], errors: list[Problem]) -> None:
        # 同时支持平铺包目录（``<dir>/xadmin.json``）与脚手架分发型目录
        # （``<dir>/<pkg>/xadmin.json``，唯一内层清单），由 load_package_manifest 统一解析。
        try:
            manifest = load_package_manifest(entry)
        except (PackageManifestError, OSError, ValueError) as exc:
            code = getattr(exc, "code", "") or "XADM-PKG-101"
            errors.append(Problem(code=code, message=str(exc), package=entry.name, path=str(entry)))
            return
        manifest_file = Path(manifest.root) / MANIFEST_FILENAME
        problems = validate_package_manifest(manifest)
        if problems:
            for item in problems:
                errors.append(
                    Problem(
                        code=item.code,
                        message=item.message,
                        package=item.package or manifest.id,
                        module=item.module,
                        path=item.path or str(manifest_file),
                    )
                )
            return
        collected.append(manifest)

    def _discover_locked(self) -> list[PackageManifest]:
        manifest_errors: list[Problem] = []
        collected: list[PackageManifest] = []
        if self._root.is_dir():
            for entry in sorted(self._root.iterdir(), key=lambda item: item.name):
                if entry.name.startswith(".") or not entry.is_dir():
                    continue
                self._load_dir_manifest(entry, collected, manifest_errors)
        resolution = resolve_plugin_order(
            collected,
            host_version=host_version(),
            sdk_version=PLUGIN_SDK_VERSION,
        )
        by_id: dict[str, PackageManifest] = {}
        for manifest in collected:
            by_id.setdefault(manifest.id, manifest)
        ordered: list[PackageManifest] = []
        for package_id in resolution.order:
            found = by_id.get(package_id)
            if found is not None:
                ordered.append(found)
        ordered.extend(by_id[package_id] for package_id in sorted(by_id) if package_id not in resolution.order)
        self._manifests = {item.id: item for item in ordered}
        self._manifest_errors = manifest_errors
        self._resolution_problems = [
            Problem(code=item.code, message=item.message, package=item.package, module=item.module)
            for item in resolution.problems
        ]
        self._order = tuple(resolution.order)
        return ordered

    def discover(self) -> list[PackageManifest]:
        """扫描运行时根目录清单并按依赖求解排序（非法清单 / 依赖问题只记录不抛）。"""

        with self._lock:
            return self._discover_locked()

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
        DB 控制面代次变化（如授权 / 撤销）时对已启用且已加载的包执行热重载，
        使新的权限上下文生效，且不重复执行 ``on_activate``。
        """

        with self._lock:
            self._sync_problems = []
            self._ensure_remote_artifacts_locked()
            self._discover_locked()
            state, generation = self._read_state_payload_locked()
            enabled_ids = set(state["enabled"])
            previous_generation = self._applied_generation
            generation_changed = previous_generation > 0 and generation != previous_generation
            integrity_reports = self._integrity_reports_locked()
            removed = self._remove_missing_locked()
            to_activate: list[str] = []
            reloaded: list[str] = []
            for package_id in self._order:
                manifest = self._manifests.get(package_id)
                if manifest is None:
                    continue
                if self._blocking_problems(package_id):
                    try:
                        self._deactivate_locked(package_id)
                    except Exception as exc:  # noqa: BLE001 依赖不满足时停用失败隔离，继续其余插件
                        logger.warning("停用存在依赖问题的运行时插件失败：%s error=%s", package_id, str(exc))
                        self._record_watch_failure(f"deactivate {package_id}: {exc}")
                    continue
                if not self._apply_integrity_locked(package_id, integrity_reports.get(package_id)):
                    continue
                existing_status = self._manager.get(package_id)
                was_enabled = existing_status is not None and existing_status.state is PluginState.ENABLED
                try:
                    self._sync_plugin_locked(package_id, manifest, enabled=package_id in enabled_ids)
                except Exception as exc:  # noqa: BLE001 单个插件同步失败隔离，不影响其他插件
                    logger.warning("运行时插件同步失败（已隔离）：package=%s error=%s", package_id, str(exc))
                    self._sync_problems.append(safe_problem(package_id, exc))
                    self._record_watch_failure(f"sync {package_id}: {exc}")
                    continue
                if generation_changed and package_id in enabled_ids and was_enabled:
                    try:
                        self._manager.reload(package_id)
                        reloaded.append(package_id)
                    except Exception as exc:  # noqa: BLE001 代次变化重载失败隔离，继续其余插件
                        logger.warning(
                            "授权 / 控制面代次变化后重载插件失败（已隔离）：package=%s error=%s", package_id, str(exc)
                        )
                        self._sync_problems.append(safe_problem(package_id, exc))
                        self._record_watch_failure(f"reload {package_id}: {exc}")
                status = self._manager.get(package_id)
                if package_id in enabled_ids and status is not None and status.state is PluginState.ENABLED:
                    to_activate.append(package_id)
            activated: list[str] = []
            for package_id in to_activate:
                try:
                    if self._activate_plugin_locked(package_id, generation):
                        activated.append(package_id)
                except Exception as exc:  # noqa: BLE001 单个激活失败隔离，不影响已启用状态
                    logger.warning("运行时插件激活失败（已隔离）：package=%s error=%s", package_id, str(exc))
                    self._sync_problems.append(safe_problem(package_id, exc))
            self._sync_installations_locked(enabled_ids, generation)
            payload = self._sync_payload_locked(removed)
            payload["generation"] = generation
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
