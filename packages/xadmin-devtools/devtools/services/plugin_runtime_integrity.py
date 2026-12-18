#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件本地落位目录完整性复核：按归档校验和清单重算落盘文件摘要.

归档安装 / 升级时把归档内的 ``checksums.txt`` 原样保留为插件目录下的
``.xadminpkg-checksums``；加载 / 同步前按安装记录（``source="runtime_archive"`` 且
``artifact_sha256`` 非空）逐条复核落盘文件摘要，并校验 ``xadmin.json`` 的 id / 版本与
安装记录一致。不一致统一返回 ``XADM-PKG-402`` 问题码。

策略开关 ``XADMIN_PLUGIN_LOCAL_VERIFY``：``strict``（默认，拒绝加载）/ ``warn``
（记录问题与告警但仍加载）/ ``off``（跳过）；非法值告警后回落 ``strict``。
非归档来源（目录复制 / 开发模式）与未托管包不参与复核。
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import PackageManifestError, Problem, load_package_manifest
from common.utils import get_logger
from devtools.services.plugin_control_plane import get_installation
from devtools.services.plugin_runtime_store import problem_dict

logger = get_logger(__name__)

#: 本地完整性复核策略环境变量
LOCAL_VERIFY_ENV = "XADMIN_PLUGIN_LOCAL_VERIFY"
MODE_STRICT = "strict"
MODE_WARN = "warn"
MODE_OFF = "off"
VALID_MODES = frozenset({MODE_STRICT, MODE_WARN, MODE_OFF})
#: 归档安装时保留在插件目录下的校验和清单文件名（隐藏文件，不参与包发现）
INSTALLED_CHECKSUMS_FILENAME = ".xadminpkg-checksums"
#: 归档校验和清单行格式（与 ``package_archive`` 构建口径一致）
_CHECKSUM_LINE = re.compile(r"^([0-9a-f]{64})  (.+)$")
_FILES_PREFIX = "files/"
#: 归档元数据条目自身（不落盘到插件目录或由专用逻辑处理）
_METADATA_ENTRIES = frozenset({"manifest.json", "checksums.txt", "sbom.json", "signature.ed25519"})
_STATUS_OK = "ok"
_STATUS_MISMATCH = "mismatch"
_STATUS_SKIPPED = "skipped"


@dataclass(frozen=True)
class InstallationIntegrity:
    """单个归档安装包的本地完整性复核结果.

    ``blocking`` 表示存在篡改 / 缺失类问题（摘要不一致、文件缺失、清单 id 不符等），
    同步时应拒绝加载；仅清单版本与控制面记录不一致（回滚 / 版本收敛过渡期）时
    ``status`` 仍为 ``mismatch`` 但不阻断同步。
    """

    package_id: str
    status: str = _STATUS_SKIPPED
    problems: tuple[Problem, ...] = ()
    blocking: bool = False

    @property
    def ok(self) -> bool:
        return self.status != _STATUS_MISMATCH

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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_checksums(install_dir: Path) -> tuple[dict[str, str] | None, list[str]]:
    """读取落盘校验和清单：返回（条目映射, 格式错误列表）；清单缺失返回 ``(None, [])``。"""

    path = install_dir / INSTALLED_CHECKSUMS_FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, []
    entries: dict[str, str] = {}
    errors: list[str] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = _CHECKSUM_LINE.match(line)
        if match is None:
            errors.append(f"完整性清单第 {index} 行格式非法")
            continue
        digest, name = match.groups()
        entries[name] = digest
    return entries, errors


def _mismatch_problem(package_id: str, message: str, path: Path | str) -> Problem:
    return Problem(code="XADM-PKG-402", message=message, package=package_id, path=str(path))


def _verify_single_entry(
    package_id: str,
    install_dir: Path,
    name: str,
    digest: str,
    manifest_digest: str,
    problems: list[Problem],
) -> bool:
    relative = name[len(_FILES_PREFIX) :]
    target = install_dir / relative
    if not target.is_file():
        problems.append(_mismatch_problem(package_id, f"插件文件缺失：{relative}", target))
        return True
    try:
        actual = _sha256_file(target)
    except OSError as exc:
        problems.append(_mismatch_problem(package_id, f"读取插件文件失败：{relative}（{exc}）", target))
        return True
    if relative == "xadmin.json":
        # 落盘的 xadmin.json 由归档 manifest.json 写入，可能与 files/xadmin.json 字节不同
        allowed = {item for item in (digest, manifest_digest) if item}
        if actual in allowed:
            return False
    elif actual == digest:
        return False
    problems.append(
        _mismatch_problem(
            package_id,
            f"插件文件摘要不一致：{relative}（期望 {digest[:12]}，实际 {actual[:12]}）",
            target,
        )
    )
    return True


def _verify_entries(
    package_id: str,
    install_dir: Path,
    entries: Mapping[str, str],
    problems: list[Problem],
) -> bool:
    manifest_digest = entries.get("manifest.json", "")
    blocking = False
    for name in sorted(entries):
        if name in _METADATA_ENTRIES or name.startswith("frontend/"):
            continue
        if not name.startswith(_FILES_PREFIX):
            continue
        blocking = (
            _verify_single_entry(package_id, install_dir, name, entries[name], manifest_digest, problems) or blocking
        )
    return blocking


def _verify_manifest_identity(
    package_id: str,
    install_dir: Path,
    installation: Any,
    problems: list[Problem],
) -> bool:
    manifest_path = install_dir / "xadmin.json"
    try:
        manifest = load_package_manifest(install_dir)
    except (PackageManifestError, OSError, ValueError) as exc:
        problems.append(_mismatch_problem(package_id, f"插件清单无法解析：{exc}", manifest_path))
        return True
    if manifest.id != package_id:
        problems.append(
            _mismatch_problem(
                package_id,
                f"插件清单 id 与安装记录不一致：{manifest.id}",
                manifest_path,
            )
        )
        return True
    expected_version = str(_field(installation, "version", "") or "").strip()
    if expected_version and str(manifest.version or "").strip() != expected_version:
        # 版本漂移在回滚 / 版本收敛关闭期间是合法过渡态，记录问题但不阻断加载
        problems.append(
            _mismatch_problem(
                package_id,
                f"插件清单版本与安装记录不一致：清单 {manifest.version} / 记录 {expected_version}",
                manifest_path,
            )
        )
    return False


def verify_installation_integrity(
    package_id: str,
    install_root: str | Path,
    installation: Any,
) -> InstallationIntegrity:
    """复核单个归档安装包的本地落位目录完整性.

    仅对 ``source="runtime_archive"`` 且 ``artifact_sha256`` 非空的安装记录生效；
    ``installation`` 可为安装记录字典或模型实例，``None`` 视为未托管跳过。
    """

    plugin_id = str(package_id or "").strip()
    if local_verify_mode() == MODE_OFF:
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
    if installation is None:
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
    source = str(_field(installation, "source", "") or "").strip()
    artifact_sha = str(_field(installation, "artifact_sha256", "") or "").strip()
    if source != "runtime_archive" or not artifact_sha:
        return InstallationIntegrity(plugin_id, _STATUS_SKIPPED)
    install_dir = Path(install_root) / plugin_id
    if not plugin_id or not install_dir.is_dir():
        problem = _mismatch_problem(plugin_id, f"插件本地目录不存在：{install_dir}", install_dir)
        return InstallationIntegrity(plugin_id, _STATUS_MISMATCH, (problem,), blocking=True)
    checksums_path = install_dir / INSTALLED_CHECKSUMS_FILENAME
    entries, parse_errors = _load_checksums(install_dir)
    problems: list[Problem] = [_mismatch_problem(plugin_id, message, checksums_path) for message in parse_errors]
    if entries is None:
        problems.append(
            _mismatch_problem(
                plugin_id,
                "缺少完整性清单 .xadminpkg-checksums，无法复核本地插件目录（请重新安装或从制品库重新拉取）",
                checksums_path,
            )
        )
        return InstallationIntegrity(plugin_id, _STATUS_MISMATCH, tuple(problems), blocking=True)
    if not entries:
        problems.append(_mismatch_problem(plugin_id, "完整性清单为空，无法复核本地插件目录", checksums_path))
        return InstallationIntegrity(plugin_id, _STATUS_MISMATCH, tuple(problems), blocking=True)
    blocking = bool(parse_errors) or _verify_entries(plugin_id, install_dir, entries, problems)
    blocking = _verify_manifest_identity(plugin_id, install_dir, installation, problems) or blocking
    status = _STATUS_MISMATCH if problems else _STATUS_OK
    return InstallationIntegrity(plugin_id, status, tuple(problems), blocking=blocking)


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
            }
            for row in rows
        }
    except Exception as exc:  # noqa: BLE001 控制面表不可用时按未托管跳过复核
        logger.debug("读取安装记录用于完整性复核失败（按未托管跳过）：%s", str(exc))
        return {}


def verify_installations(
    package_ids: Iterable[str],
    install_root: str | Path,
) -> dict[str, InstallationIntegrity]:
    """批量复核多个包的本地目录完整性（单次查询安装记录，非托管包返回 skipped）。"""

    ids = list(dict.fromkeys(str(item).strip() for item in package_ids if str(item or "").strip()))
    if not ids or local_verify_mode() == MODE_OFF:
        return {package_id: InstallationIntegrity(package_id, _STATUS_SKIPPED) for package_id in ids}
    records = _load_installation_records(ids)
    return {
        package_id: verify_installation_integrity(package_id, install_root, records.get(package_id))
        for package_id in ids
    }


def integrity_status_map(package_ids: Iterable[str], install_root: str | Path) -> dict[str, str]:
    """批量返回 ``package_id -> ok|mismatch|skipped``（查询面展示用）.

    先按落盘校验和清单标记筛选候选，非归档安装目录直接 skipped，避免列表 / 状态
    查询在无归档插件时多出控制面查询；完整复核仍以 :func:`verify_installations` 为准。
    """

    ids = list(dict.fromkeys(str(item or "").strip() for item in package_ids))
    root = Path(install_root)
    candidates = [
        package_id for package_id in ids if package_id and (root / package_id / INSTALLED_CHECKSUMS_FILENAME).is_file()
    ]
    result = {package_id: _STATUS_SKIPPED for package_id in ids}
    if not candidates:
        return result
    reports = verify_installations(candidates, root)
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
        """批量复核归档安装包的本地目录完整性（策略 off 时跳过，非托管包返回 skipped）。"""

        if local_verify_mode() == MODE_OFF:
            return {}
        try:
            return verify_installations(self._order, self._root)
        except Exception as exc:  # noqa: BLE001 完整性复核异常不得阻断同步主流程
            logger.warning("运行时插件本地完整性复核异常（已忽略）：%s", str(exc))
            return {}

    def _apply_integrity_locked(self, package_id: str, report: InstallationIntegrity | None) -> bool:
        """按复核结果决定是否允许同步：返回 ``False`` 表示 strict 模式下应跳过加载。"""

        if report is None or report.status != _STATUS_MISMATCH:
            return True
        mode = local_verify_mode()
        if not report.blocking:
            logger.warning(
                "运行时插件本地版本与安装记录不一致（不阻断加载）：package=%s problems=%s",
                package_id,
                "; ".join(item.message for item in report.problems),
            )
            return True
        self._sync_problems.extend(report.problems)
        logger.warning(
            "运行时插件本地完整性校验未通过：package=%s mode=%s problems=%s",
            package_id,
            mode,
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
