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
``strict`` 下同样不可加载。控制面安装记录读取失败时显式返回 ``unavailable``
（blocking），不冒充「未托管」；复核结果按包含廉价目录指纹的缓存键在进程内复用。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import Problem
from common.utils import get_logger
from devtools.services.plugin_runtime_store import BACKEND_DB, BACKEND_FILE, problem_dict

from .plugin_runtime_integrity_cache import (
    integrity_cache_key,
    lookup_integrity_report,
    save_integrity_report,
)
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
_STATUS_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class InstallationIntegrity:
    """单个归档安装包的本地完整性复核结果."""

    package_id: str
    status: str = _STATUS_SKIPPED
    problems: tuple[Problem, ...] = ()
    blocking: bool = False

    @property
    def ok(self) -> bool:
        return self.status not in (_STATUS_MISMATCH, _STATUS_UNAVAILABLE) and not self.blocking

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
    use_cache: bool = True,
) -> InstallationIntegrity:
    """复核单个归档安装包的本地落位目录完整性.

    ``installation`` 可为安装记录字典或模型实例，``None`` 视为未托管跳过。
    ``promote=True`` 时先复制私有快照、在快照上复核，通过后原子替换落位目录，
    并强制重算缓存；``use_cache=False`` 为显式重算入口（结果仍回填缓存）。
    """

    plugin_id = str(package_id or "").strip()
    mode = local_verify_mode()
    if mode == MODE_OFF:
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
    cache_key = ""
    if use_cache and not promote:
        cache_key = integrity_cache_key(plugin_id, install_root, installation, mode)
        cached = lookup_integrity_report(cache_key)
        if isinstance(cached, InstallationIntegrity):
            return cached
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
    report = InstallationIntegrity(plugin_id, status, tuple(problems), blocking=bool(problems))
    if not promote or not problems:
        save_key = cache_key or integrity_cache_key(plugin_id, install_root, installation, mode)
        save_integrity_report(save_key, plugin_id, report)
    return report


def _load_installation_records(package_ids: list[str]) -> tuple[dict[str, dict[str, Any]], str]:
    """读取控制面安装记录；返回 ``(records, error)``，``error`` 非空表示控制面不可用."""

    if not package_ids:
        return {}, ""
    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        # AppConfig.ready() 阶段 apps.ready 尚未置 True，但模型已就绪（models_ready）。
        if not (settings.configured and django_apps.models_ready):
            return {}, "控制面未就绪"
        from devtools.models import PackageInstallation

        rows = PackageInstallation.objects.filter(package_id__in=package_ids)
        records = {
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
        return records, ""
    except Exception as exc:  # noqa: BLE001 控制面不可用时返回显式错误，由上层按策略 fail-closed
        logger.debug("读取安装记录用于完整性复核失败：%s", str(exc))
        return {}, (str(exc) or type(exc).__name__)


def _unavailable_report(package_id: str, reason: str) -> InstallationIntegrity:
    problem = Problem(
        code="XADM-PKG-402",
        message=f"控制面安装记录不可用，无法确认插件完整性：{reason}",
        package=package_id,
    )
    return InstallationIntegrity(package_id, _STATUS_UNAVAILABLE, (problem,), blocking=True)


def _failed_report(package_id: str, exc: Exception) -> InstallationIntegrity:
    problem = Problem(code="XADM-PKG-402", message=f"本地完整性复核异常：{exc}", package=package_id)
    return InstallationIntegrity(package_id, _STATUS_MISMATCH, (problem,), blocking=True)


def _verify_with_records(
    ids: list[str],
    install_root: str | Path,
    records: dict[str, dict[str, Any]],
    error: str,
    *,
    fail_closed: bool,
) -> dict[str, InstallationIntegrity]:
    if error:
        if not fail_closed:
            logger.debug("控制面安装记录不可用（未启用控制面数据库，按未托管跳过）：%s", error)
            return {package_id: InstallationIntegrity(package_id, _STATUS_SKIPPED) for package_id in ids}
        logger.warning("控制面安装记录不可用，本地完整性复核按不通过处理：%s", error)
        return {package_id: _unavailable_report(package_id, error) for package_id in ids}
    reports: dict[str, InstallationIntegrity] = {}
    for package_id in ids:
        try:
            reports[package_id] = verify_installation_integrity(package_id, install_root, records.get(package_id))
        except Exception as exc:  # noqa: BLE001 单个包复核异常不得中断其余插件，按不通过处理
            logger.warning("运行时插件本地完整性复核异常：package=%s error=%s", package_id, str(exc))
            reports[package_id] = _failed_report(package_id, exc)
    return reports


def verify_installations(
    package_ids: Iterable[str],
    install_root: str | Path,
    *,
    fail_closed: bool = True,
) -> dict[str, InstallationIntegrity]:
    """批量复核多个包的本地目录完整性（单次查询安装记录，非托管包返回 skipped）.

    控制面安装记录读取失败时默认按 unavailable（blocking）返回，避免把读取异常
    误判为「未托管」而放行；仅文件状态后端（未启用控制面）可显式关闭 fail-closed。
    """

    ids = list(dict.fromkeys(str(item).strip() for item in package_ids if str(item or "").strip()))
    if not ids or local_verify_mode() == MODE_OFF:
        return {package_id: InstallationIntegrity(package_id, _STATUS_SKIPPED) for package_id in ids}
    records, error = _load_installation_records(ids)
    return _verify_with_records(ids, install_root, records, error, fail_closed=fail_closed)


def integrity_status_map(
    package_ids: Iterable[str],
    install_root: str | Path,
    *,
    fail_closed: bool = True,
) -> dict[str, str]:
    """批量返回 ``package_id -> ok|mismatch|skipped|unavailable``（查询面展示用）."""

    ids = list(dict.fromkeys(str(item or "").strip() for item in package_ids))
    result = {package_id: _STATUS_SKIPPED for package_id in ids}
    if local_verify_mode() == MODE_OFF:
        return result
    records, error = _load_installation_records([package_id for package_id in ids if package_id])
    if error:
        if not fail_closed:
            return result
        logger.warning("控制面安装记录不可用，完整性状态标记为 unavailable：%s", error)
        return {package_id: _STATUS_UNAVAILABLE for package_id in ids}
    candidates = [
        package_id
        for package_id, record in records.items()
        if record.get("source") == "runtime_archive" and record.get("artifact_sha256")
    ]
    if not candidates:
        return result
    reports = _verify_with_records(candidates, install_root, records, "", fail_closed=fail_closed)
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

    def _integrity_fail_closed(self) -> bool:
        """控制面安装记录读取失败是否按阻断处理（仅文件状态后端豁免）.

        文件后端是未启用控制面的本地 / 开发语义（常见于无数据库或测试环境），
        读不到控制面记录属于预期，不能因此阻断所有目录插件；只要启用了控制面
        （数据库后端）或改走显式复核入口，读取异常一律返回 ``unavailable`` 并阻断。
        """

        backend = str(getattr(self, "state_backend", BACKEND_DB) or BACKEND_DB)
        return backend != BACKEND_FILE

    def _integrity_reports_locked(self) -> dict[str, InstallationIntegrity]:
        """批量复核归档安装包的本地目录完整性；异常时 fail-closed 返回不通过报告."""

        if local_verify_mode() == MODE_OFF:
            return {}
        try:
            return verify_installations(self._order, self._root, fail_closed=self._integrity_fail_closed())
        except Exception as exc:  # noqa: BLE001 复核基础设施异常不得放行加载
            logger.warning("运行时插件本地完整性复核异常（fail-closed）：%s", str(exc))
            return {package_id: _failed_report(package_id, exc) for package_id in self._order}

    def _strict_installation_record(self, package_id: str) -> tuple[Any, InstallationIntegrity | None]:
        """严格读取单个包的安装记录；返回 ``(记录, 阻断报告)``，记录缺失或读取失败不静默放过."""

        records, error = _load_installation_records([package_id])
        if error:
            logger.warning("运行时插件快照复核读取安装记录失败（fail-closed）：%s", error)
            return None, _unavailable_report(package_id, error)
        record = records.get(package_id)
        if record is None:
            return None, _unavailable_report(package_id, "控制面缺少该插件的安装记录")
        return record, None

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
            record, blocking_report = self._strict_installation_record(package_id)
            if blocking_report is not None:
                return blocking_report
            return verify_installation_integrity(package_id, self._root, record, promote=True)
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
                revoke = getattr(self, "_revoke_security_context_best_effort", None)
                if callable(revoke):
                    revoke(package_id)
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
            if local_verify_mode() == MODE_OFF:
                report = InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
            else:
                records, error = _load_installation_records([plugin_id])
                if error:
                    logger.warning("运行时插件完整性复核读取安装记录失败（fail-closed）：%s", error)
                    report = _unavailable_report(plugin_id, error)
                else:
                    report = verify_installation_integrity(
                        plugin_id, self._root, records.get(plugin_id), use_cache=False
                    )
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
