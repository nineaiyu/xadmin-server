#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件本地落位目录完整性复核.

信任根不是落盘目录里的 ``.xadminpkg-checksums``，而是控制面安装记录
``artifact_sha256`` 锚定的制品库归档：先校验制品摘要，再解析归档内清单并逐条
复核成员摘要，最终得到后端与前端扩展应落位的完整文件树。随后扫描整个落位目录
（缺失、篡改、多余文件、符号链接、解析后逃出根目录均拒绝）与前端扩展目录；首次
加载前在私有快照上复核通过后原子切换到落位目录，再加载该已验证快照。

策略开关 ``XADMIN_PLUGIN_LOCAL_VERIFY``：``strict``（默认，不通过拒绝加载）/
``warn``（记录问题与告警但仍加载）/ ``off``（跳过）；非法值告警后回落 ``strict``。
非归档来源与未托管包不参与复核；归档安装缺少制品锚点时显式 ``skipped`` 且带告警，
``strict`` 下同样不可加载。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import Problem
from common.utils import get_logger
from devtools.services.plugin_control_plane import get_installation
from devtools.services.plugin_runtime_store import problem_dict

from .plugin_runtime_integrity_scan import promote_verified_snapshot, scan_verified_tree
from .plugin_runtime_integrity_trust import TrustResolution, load_trusted_installation

logger = get_logger(__name__)

#: 本地完整性复核策略环境变量
LOCAL_VERIFY_ENV = "XADMIN_PLUGIN_LOCAL_VERIFY"
MODE_STRICT = "strict"
MODE_WARN = "warn"
MODE_OFF = "off"
VALID_MODES = frozenset({MODE_STRICT, MODE_WARN, MODE_OFF})
#: 归档安装时保留在插件目录下的校验和清单文件名（隐藏文件，不参与包发现）
INSTALLED_CHECKSUMS_FILENAME = ".xadminpkg-checksums"
_STATUS_OK = "ok"
_STATUS_MISMATCH = "mismatch"
_STATUS_SKIPPED = "skipped"


@dataclass(frozen=True)
class InstallationIntegrity:
    """单个归档安装包的本地完整性复核结果."""

    package_id: str
    status: str = _STATUS_SKIPPED
    problems: tuple[Problem, ...] = ()
    blocking: bool = False

    @property
    def ok(self) -> bool:
        return self.status != _STATUS_MISMATCH and not self.blocking

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_id": self.package_id,
            "ok": self.ok,
            "integrity": self.status,
            "problems": [problem_dict(item) for item in self.problems],
        }


def local_verify_mode() -> str:
    """解析本地完整性复核策略（默认 ``strict``；非法值告警后回落 ``strict``）。"""

    raw = os.environ.get(LOCAL_VERIFY_ENV, "").strip().lower()
    if not raw:
        return MODE_STRICT
    if raw in VALID_MODES:
        return raw
    logger.warning("XADMIN_PLUGIN_LOCAL_VERIFY 取值非法（%s），回落 strict", raw)
    return MODE_STRICT


def _field(installation: Any, key: str, default: Any = "") -> Any:
    if installation is None:
        return default
    if isinstance(installation, Mapping):
        return installation.get(key, default)
    return getattr(installation, key, default)


def _resolution_report(package_id: str, resolution: TrustResolution) -> InstallationIntegrity:
    if resolution.missing_artifact:
        logger.warning(
            "运行时插件缺少制品库锚点（本地完整性显式跳过，strict 下不加载）：package=%s problems=%s",
            package_id,
            "; ".join(item.message for item in resolution.problems),
        )
        return InstallationIntegrity(package_id, _STATUS_SKIPPED, resolution.problems, blocking=True)
    return InstallationIntegrity(package_id, _STATUS_MISMATCH, resolution.problems, blocking=True)


def verify_installation_integrity(
    package_id: str,
    install_root: str | Path,
    installation: Any,
    *,
    promote: bool = False,
) -> InstallationIntegrity:
    """复核单个归档安装包的本地落位目录完整性.

    ``installation`` 可为安装记录字典或模型实例，``None`` 视为未托管跳过。
    ``promote=True`` 时先复制私有快照、在快照上复核，通过后原子替换落位目录。
    """

    plugin_id = str(package_id or "").strip()
    if local_verify_mode() == MODE_OFF:
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
    if installation is None:
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
    source = str(_field(installation, "source", "") or "").strip()
    artifact_sha = str(_field(installation, "artifact_sha256", "") or "").strip()
    if source != "runtime_archive":
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
    if not artifact_sha:
        problem = Problem(
            code="XADM-PKG-402",
            message="安装记录缺少制品摘要，无法锚定本地完整性复核",
            package=plugin_id,
        )
        logger.warning(
            "运行时插件缺少制品锚点（本地完整性显式跳过，strict 下不加载）：package=%s problems=%s",
            plugin_id,
            problem.message,
        )
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED, (problem,), blocking=True)
    root = Path(install_root)
    resolution = load_trusted_installation(plugin_id, installation, install_dir=root / plugin_id)
    if resolution.tree is None:
        return _resolution_report(plugin_id, resolution)
    tree = resolution.tree
    problems: list[Problem] = list(resolution.problems)
    if promote:
        problems.extend(promote_verified_snapshot(plugin_id, root / plugin_id, tree))
    else:
        scan_verified_tree(plugin_id, root, tree, problems)
    status = _STATUS_MISMATCH if problems else _STATUS_OK
    return InstallationIntegrity(plugin_id, status, tuple(problems), blocking=bool(problems))


def _load_installation_records(package_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not package_ids:
        return {}
    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        if not (settings.configured and django_apps.ready):
            return {}
        from devtools.models import PackageInstallation

        rows = PackageInstallation.objects.filter(package_id__in=package_ids)
        return {
            str(row.package_id): {
                "package_id": row.package_id,
                "version": row.version,
                "source": row.source,
                "artifact_sha256": row.artifact_sha256,
                "path": row.path,
                "frontend_id": row.frontend_id,
                "frontend_version": row.frontend_version,
                "extensions_dir": row.extensions_dir,
            }
            for row in rows
        }
    except Exception as exc:  # noqa: BLE001 控制面表不可用时按未托管跳过复核
        logger.debug("读取安装记录用于完整性复核失败（按未托管跳过）：%s", str(exc))
        return {}


def _failed_report(package_id: str, exc: Exception) -> InstallationIntegrity:
    problem = Problem(code="XADM-PKG-402", message=f"本地完整性复核异常：{exc}", package=package_id)
    return InstallationIntegrity(package_id, _STATUS_MISMATCH, (problem,), blocking=True)


def verify_installations(
    package_ids: Iterable[str],
    install_root: str | Path,
) -> dict[str, InstallationIntegrity]:
    """批量复核多个包的本地目录完整性（单次查询安装记录，非托管包返回 skipped）。"""

    ids = list(dict.fromkeys(str(item).strip() for item in package_ids if str(item or "").strip()))
    if not ids or local_verify_mode() == MODE_OFF:
        return {package_id: InstallationIntegrity(package_id, _STATUS_SKIPPED) for package_id in ids}
    records = _load_installation_records(ids)
    reports: dict[str, InstallationIntegrity] = {}
    for package_id in ids:
        try:
            reports[package_id] = verify_installation_integrity(package_id, install_root, records.get(package_id))
        except Exception as exc:  # noqa: BLE001 单个包复核异常不得中断其余插件，按不通过处理
            logger.warning("运行时插件本地完整性复核异常：package=%s error=%s", package_id, str(exc))
            reports[package_id] = _failed_report(package_id, exc)
    return reports


def integrity_status_map(package_ids: Iterable[str], install_root: str | Path) -> dict[str, str]:
    """批量返回 ``package_id -> ok|mismatch|skipped``（查询面展示用）."""

    ids = list(dict.fromkeys(str(item or "").strip() for item in package_ids))
    result = {package_id: _STATUS_SKIPPED for package_id in ids}
    if local_verify_mode() == MODE_OFF:
        return result
    records = _load_installation_records([package_id for package_id in ids if package_id])
    candidates = [
        package_id
        for package_id, record in records.items()
        if record.get("source") == "runtime_archive" and record.get("artifact_sha256")
    ]
    if not candidates:
        return result
    reports = verify_installations(candidates, install_root)
    for package_id, report in reports.items():
        result[package_id] = report.status
    return result


class RuntimeIntegrityMixin:
    """宿主本地完整性复核 mixin（同步前复核 / 停用决策 / 只读校验接口）。"""

    _root: Path
    _lock: Any
    _order: tuple[str, ...]
    _manifests: dict[str, Any]
    _manager: Any
    _sync_problems: list[Problem]

    if TYPE_CHECKING:

        def _discover_locked(self) -> list[Any]: ...

        def _deactivate_locked(self, package_id: str) -> None: ...

        def _record_watch_failure(self, message: str) -> None: ...

    def _integrity_reports_locked(self) -> dict[str, InstallationIntegrity]:
        """批量复核归档安装包的本地目录完整性；异常时 fail-closed 返回不通过报告."""

        if local_verify_mode() == MODE_OFF:
            return {}
        try:
            return verify_installations(self._order, self._root)
        except Exception as exc:  # noqa: BLE001 复核基础设施异常不得放行加载
            logger.warning("运行时插件本地完整性复核异常（fail-closed）：%s", str(exc))
            return {package_id: _failed_report(package_id, exc) for package_id in self._order}

    def _promote_if_needed_locked(
        self, package_id: str, report: InstallationIntegrity, *, force: bool = False
    ) -> InstallationIntegrity:
        """复核通过时在私有快照上复核并原子切换，只在当前加载态与磁盘一致时跳过."""

        if report.status != _STATUS_OK or report.problems or report.blocking:
            return report
        try:
            from common.core.plugin.lifecycle import PluginState

            if not force:
                status = self._manager.get(package_id)
                manifest = self._manifests.get(package_id)
                if status is not None and status.state is PluginState.ENABLED and manifest is not None:
                    same_path = Path(str(status.path)).resolve() == manifest.root.resolve()
                    if same_path and status.version == manifest.version:
                        return report
            return verify_installation_integrity(package_id, self._root, get_installation(package_id), promote=True)
        except Exception as exc:  # noqa: BLE001 快照复核失败按不通过处理
            logger.warning("运行时插件私有快照复核失败：package=%s error=%s", package_id, str(exc))
            return _failed_report(package_id, exc)

    def _apply_integrity_locked(
        self,
        package_id: str,
        report: InstallationIntegrity | None,
        *,
        enabled: bool = False,
        force_promote: bool = False,
    ) -> bool:
        """按复核结果决定是否允许同步：返回 ``False`` 表示 strict 模式下应跳过加载。"""

        if report is None:
            return True
        if enabled:
            report = self._promote_if_needed_locked(package_id, report, force=force_promote)
        if report.status == _STATUS_SKIPPED and not report.problems and not report.blocking:
            return True
        if not report.problems and report.status == _STATUS_OK and not report.blocking:
            return True
        mode = local_verify_mode()
        if not report.blocking:
            logger.warning(
                "运行时插件本地完整性存在非阻断问题：package=%s problems=%s",
                package_id,
                "; ".join(item.message for item in report.problems),
            )
            return True
        self._sync_problems.extend(report.problems)
        logger.warning(
            "运行时插件本地完整性校验未通过：package=%s mode=%s status=%s problems=%s",
            package_id,
            mode,
            report.status,
            "; ".join(item.message for item in report.problems),
        )
        if mode == MODE_STRICT:
            try:
                self._deactivate_locked(package_id)
            except Exception as exc:  # noqa: BLE001 完整性不通过时停用失败隔离，继续其余插件
                logger.warning("完整性不通过后停用运行时插件失败：package=%s error=%s", package_id, str(exc))
                self._record_watch_failure(f"deactivate {package_id}: {exc}")
            return False
        return True

    def _reload_integrity_problems_locked(self, package_id: str) -> list[Problem]:
        """热重载前强制复核并切换到新快照；返回阻断问题（空列表表示允许继续重载）."""

        if local_verify_mode() == MODE_OFF:
            return []
        report = self._integrity_reports_locked().get(package_id)
        if report is None:
            return []
        before = len(self._sync_problems)
        if self._apply_integrity_locked(package_id, report, enabled=True, force_promote=True):
            return []
        return [item for item in self._sync_problems[before:] if item.package == package_id] or [
            Problem(code="XADM-PKG-402", message="本地完整性校验未通过，拒绝重载", package=package_id)
        ]

    def verify_installation(self, package_id: str) -> dict[str, Any]:
        """复核指定插件本地落位目录完整性，返回结构化结果（未知插件返回 ``XADM-PKG-301``）。"""

        plugin_id = str(package_id or "").strip()
        with self._lock:
            self._discover_locked()
            manifest = self._manifests.get(plugin_id)
            status = self._manager.get(plugin_id)
            target = self._root / plugin_id if plugin_id else self._root
            if manifest is None and status is None and not (plugin_id and target.exists()):
                problem = Problem(code="XADM-PKG-301", message=f"未找到运行时插件：{plugin_id}", package=plugin_id)
                return {
                    "package_id": plugin_id,
                    "ok": False,
                    "integrity": _STATUS_SKIPPED,
                    "mode": local_verify_mode(),
                    "error": problem.message,
                    "problems": [problem_dict(problem)],
                }
            report = verify_installation_integrity(plugin_id, self._root, get_installation(plugin_id))
            payload = report.to_dict()
            payload["mode"] = local_verify_mode()
            payload["error"] = report.problems[0].message if report.problems else ""
            return payload


__all__ = [
    "INSTALLED_CHECKSUMS_FILENAME",
    "LOCAL_VERIFY_ENV",
    "MODE_OFF",
    "MODE_STRICT",
    "MODE_WARN",
    "VALID_MODES",
    "InstallationIntegrity",
    "RuntimeIntegrityMixin",
    "integrity_status_map",
    "local_verify_mode",
    "verify_installation_integrity",
    "verify_installations",
]
