#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件制品分发 mixin：多节点共享控制面时自动拉取缺失归档并收敛启用.

- ``_ensure_remote_artifacts_locked``：在 ``sync()`` 发现清单前调用（仅 DB 状态后端）。
  读取控制面中 ``enabled=True`` / ``mode="runtime"`` / ``source="runtime_archive"`` 且
  ``artifact_sha256`` 非空的安装记录；仅当本节点不存在该 ``package_id`` 的有效插件目录
  （含可解析的 ``xadmin.json``）时，从制品库取字节、校验 sha256、写临时归档并调用
  ``install_archive_files(..., overwrite=False, policy="allow-unsigned", record_installation=False)``
  落位到本节点根目录。不覆盖既有 ``PackageInstallation.path``，也不调用 ``claim_activation``
  （激活仍由正常 sync 流程的 DB 单写语义处理）。
- 版本强收敛：本地缺失该 plugin 时以 ``overwrite=False`` 拉取；本地已有有效清单且控制面
  安装记录 ``version`` 非空并与本地不一致时以 ``overwrite=True`` 覆盖（旧版本移入
  ``.history``，前端扩展一并替换）；``row.version`` 为空或版本一致时跳过。关闭
  ``XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION`` 则维持仅拉取缺失插件的旧行为。
- 失败隔离：缺制品（未写入或超过大小上限）、摘要不一致、落位失败均转为 ``Problem``
  记入宿主同步问题与告警日志，不抛异常、不影响其他插件；失败时本地旧版本保持不动。
- ``remove_archive``：卸载归档安装的插件（删本地目录 / 历史 / 安装记录 / 制品并同步）；
  ``_cleanup_removed_plugin_artifacts_locked``：本地目录被移除且安装记录归属本节点时清理制品。
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import (
    PackageManifest,
    PackageManifestError,
    Problem,
    load_package_manifest,
)
from common.utils import get_logger
from devtools.services.plugin_artifact_store import (
    artifact_sync_version_enabled,
    delete_package_artifacts,
    fetch_package_artifact,
)
from devtools.services.plugin_control_plane import delete_installation
from devtools.services.plugin_runtime_archive import install_archive_files
from devtools.services.plugin_runtime_archive_io import cleanup_dir
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)
from devtools.services.plugin_runtime_history import history_dir
from devtools.services.plugin_runtime_integrity_cache import invalidate_integrity_cache
from devtools.services.plugin_runtime_store import (
    BACKEND_DB,
    problem_dict,
    read_state_for,
    write_state_for,
)

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager

logger = get_logger(__name__)


class RuntimeArtifactsMixin:
    """制品自动拉取与卸载清理 mixin（依赖宿主已初始化根目录 / 锁 / 状态后端）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _manifests: dict[str, PackageManifest]
    _sync_problems: list[Problem]
    _order: tuple[str, ...]
    state_backend: str

    if TYPE_CHECKING:

        def sync(self, *, actor: Any = None) -> dict[str, Any]: ...

        def _discover_locked(self) -> list[PackageManifest]: ...

        def _list_plugins_locked(self) -> list[dict[str, Any]]: ...

    # ------------------------------------------------------------ 制品自动拉取

    def _local_plugin_manifests_locked(self) -> dict[str, PackageManifest]:
        """扫描本节点运行时根，返回本地已有有效清单的插件 ``id → 清单`` 映射。"""

        manifests: dict[str, PackageManifest] = {}
        if not self._root.is_dir():
            return manifests
        try:
            entries = sorted(self._root.iterdir(), key=lambda item: item.name)
        except OSError:
            return manifests
        for entry in entries:
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            try:
                manifest = load_package_manifest(entry)
            except (PackageManifestError, OSError, ValueError):
                continue
            manifests.setdefault(str(manifest.id), manifest)
        return manifests

    def _local_plugin_ids_locked(self) -> set[str]:
        """扫描本节点运行时根，返回本地已有有效清单的插件 id 集合。"""

        return set(self._local_plugin_manifests_locked())

    def _pending_remote_artifacts_locked(self) -> list[tuple[str, str, bool]]:
        """返回需从控制面拉取的 ``(package_id, sha256, overwrite)`` 列表。

        本地缺失该插件时拉取（``overwrite=False``）；本地已有且控制面 ``version`` 非空并
        与本地清单版本不一致时按强收敛覆盖（``overwrite=True``，旧版本移入 ``.history``）。
        关闭 ``XADMIN_PLUGIN_ARTIFACT_SYNC_VERSION`` 时仅补齐缺失插件，保持旧行为。
        """

        if self.state_backend != BACKEND_DB:
            return []
        try:
            from devtools.models import PackageInstallation

            rows = list(
                PackageInstallation.objects.filter(
                    enabled=True,
                    mode="runtime",
                    source="runtime_archive",
                )
                .exclude(artifact_sha256="")
                .order_by("package_id")
            )
        except Exception as exc:  # noqa: BLE001 控制面表不可用时跳过自动拉取
            logger.warning("读取控制面制品分发清单失败（跳过自动拉取）：%s", str(exc))
            return []
        if not rows:
            return []
        local_manifests = self._local_plugin_manifests_locked()
        sync_version = artifact_sync_version_enabled()
        targets: list[tuple[str, str, bool]] = []
        for row in rows:
            package_id = str(row.package_id or "").strip()
            sha256 = str(row.artifact_sha256 or "").strip().lower()
            if not package_id or not sha256:
                continue
            local = local_manifests.get(package_id)
            if local is None:
                targets.append((package_id, sha256, False))
                continue
            if not sync_version:
                continue
            target_version = str(getattr(row, "version", "") or "").strip()
            if target_version and str(local.version or "").strip() != target_version:
                targets.append((package_id, sha256, True))
        return targets

    def _write_temp_archive_locked(self, blob: bytes) -> Path:
        """把制品字节写入运行时根下隐藏临时归档（点号前缀，避免被发现 / 快照误判）。"""

        self._root.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".artifact-", suffix=".xadminpkg", dir=str(self._root))
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(blob)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass
            raise
        return path

    def _pull_remote_artifact_locked(self, package_id: str, sha256: str, *, overwrite: bool = False) -> Problem | None:
        """拉取并落位单个制品；成功返回 ``None``，失败返回可诊断问题（不覆盖本地时见 ``overwrite``）。"""

        blob = fetch_package_artifact(package_id, sha256)
        if blob is None:
            logger.warning("控制面缺少插件制品，无法自动拉取：package=%s sha256=%s", package_id, sha256)
            return Problem(
                code="XADM-PKG-404",
                message=(
                    f"控制面缺少插件制品：{package_id}（sha256={sha256[:12]}），无法自动拉取到本节点；"
                    "请在安装节点重新安装归档或手工拷贝（也可能因超过制品大小上限未写入）"
                ),
                package=package_id,
            )
        actual = hashlib.sha256(blob).hexdigest()
        if actual != sha256:
            logger.warning(
                "插件制品摘要校验不一致，已跳过自动拉取：package=%s expected=%s actual=%s",
                package_id,
                sha256,
                actual,
            )
            return Problem(
                code="XADM-PKG-402",
                message=f"插件制品摘要校验不一致：{package_id}（期望 {sha256}，实际 {actual}）",
                package=package_id,
            )
        temp_path: Path | None = None
        result = None
        try:
            temp_path = self._write_temp_archive_locked(blob)
            result = install_archive_files(
                temp_path,
                self._root,
                overwrite=overwrite,
                policy="allow-unsigned",
                record_installation=False,
            )
        except Exception as exc:  # noqa: BLE001 远端制品自动落位失败隔离为问题记录
            logger.warning("自动拉取插件制品失败：package=%s error=%s", package_id, str(exc))
            return Problem(
                code="XADM-PKG-409",
                message=f"自动拉取插件制品失败：{package_id}：{exc}",
                package=package_id,
            )
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
        if result is not None and result.ok:
            return None
        first = (
            result.problems[0]
            if result is not None and result.problems
            else Problem(code="XADM-PKG-409", message=f"自动拉取插件制品落位失败：{package_id}", package=package_id)
        )
        logger.warning("自动拉取插件制品落位失败：package=%s code=%s message=%s", package_id, first.code, first.message)
        return Problem(
            code=first.code,
            message=first.message,
            package=first.package or package_id,
            module=first.module,
            path=first.path,
        )

    def _ensure_remote_artifacts_locked(self) -> None:
        """按控制面安装记录补齐本节点缺失 / 版本落后的归档插件（异常隔离，不阻断同步）。

        回滚等主动换版本的同步期间会临时挂起制品拉取（``_artifact_sync_suspended``），
        避免控制面旧记录把刚恢复的历史版本再次覆盖回去。
        """

        if getattr(self, "_artifact_sync_suspended", False):
            return
        for package_id, sha256, overwrite in self._pending_remote_artifacts_locked():
            problem = self._pull_remote_artifact_locked(package_id, sha256, overwrite=overwrite)
            if problem is not None:
                self._sync_problems.append(problem)

    # ------------------------------------------------------------ 卸载清理

    def _remove_archive_failure(self, package_id: str, problem: Problem) -> dict[str, Any]:
        return {
            "ok": False,
            "action": "remove",
            "id": package_id,
            "package_id": package_id,
            "plugin": None,
            "error": problem.message,
            "problems": [problem_dict(problem)],
            "order": list(self._order),
            "plugins": self._list_plugins_locked(),
        }

    def _remove_local_plugin_locked(self, package_id: str) -> Problem | None:
        target_dir = self._root / package_id
        try:
            if target_dir.is_dir() and not target_dir.is_symlink():
                cleanup_dir(target_dir)
            elif target_dir.exists() or target_dir.is_symlink():
                target_dir.unlink()
        except OSError as exc:
            return Problem(
                code="XADM-PKG-409",
                message=f"删除插件目录失败：{exc}",
                package=package_id,
                path=str(target_dir),
            )
        history = history_dir(self._root, package_id)
        if history.exists():
            cleanup_dir(history)
        invalidate_integrity_cache(package_id)
        return None

    def _remove_archive_state_locked(self, package_id: str) -> Problem | None:
        enabled = read_state_for(self._root, self.state_backend)["enabled"]
        if package_id not in enabled:
            return None
        try:
            write_state_for(
                self._root,
                [item for item in enabled if item != package_id],
                self.state_backend,
            )
        except Exception as exc:  # noqa: BLE001 状态写入失败转结构化问题
            return Problem(code="XADM-PKG-409", message=f"写入控制面状态失败：{exc}", package=package_id)
        return None

    def _remove_archive_locked(self, package_id: str) -> dict[str, Any]:
        self._discover_locked()
        target_dir = self._root / package_id
        known = package_id in self._manifests or self._manager.get(package_id) is not None
        if not known and not target_dir.exists():
            return self._remove_archive_failure(
                package_id,
                Problem(code="XADM-PKG-301", message=f"未找到运行时插件：{package_id}", package=package_id),
            )
        problem = self._remove_local_plugin_locked(package_id)
        if problem is not None:
            return self._remove_archive_failure(package_id, problem)
        problem = self._remove_archive_state_locked(package_id)
        if problem is not None:
            return self._remove_archive_failure(package_id, problem)
        delete_package_artifacts(package_id)
        delete_installation(package_id)
        payload = self.sync()
        return {
            "ok": True,
            "action": "remove",
            "id": package_id,
            "package_id": package_id,
            "plugin": None,
            "error": "",
            "problems": payload.get("problems", []),
            "order": list(self._order),
            "plugins": payload.get("plugins", []),
            "removed": payload.get("removed", []),
        }

    def remove_archive(self, package_id: str) -> dict[str, Any]:
        """卸载归档安装的运行时插件：删除本地目录 / 历史、启用意图、安装记录与制品。"""

        package_text = str(package_id or "").strip()
        with self._lock:
            if not package_text:
                problem = Problem(code="XADM-PKG-102", message="package id 不能为空")
                return self._remove_archive_failure(package_text, problem)
            try:
                with control_plane_lock(owner=f"remove:{package_text}"):
                    return self._remove_archive_locked(package_text)
            except ControlPlaneBusyError as exc:
                return self._remove_archive_failure(package_text, control_plane_problem(exc, package_text))

    def _cleanup_removed_plugin_artifacts_locked(self, package_id: str) -> None:
        """宿主移除缺失目录后清理制品：仅安装记录路径归属本节点时删除，避免多节点误删。"""

        if self.state_backend != BACKEND_DB:
            return
        try:
            from devtools.models import PackageInstallation

            row = PackageInstallation.objects.filter(package_id=package_id).first()
            if row is None:
                return
            root_prefix = str(self._root).rstrip("/") + "/"
            if not str(row.path or "").startswith(root_prefix):
                return
            delete_package_artifacts(package_id, str(row.artifact_sha256 or "").strip() or None)
        except Exception as exc:  # noqa: BLE001 清理制品失败仅告警
            logger.warning("清理已移除插件制品失败：package=%s error=%s", package_id, str(exc))
