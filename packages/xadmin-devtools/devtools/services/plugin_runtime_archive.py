#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件归档安装：复用 ``.xadminpkg`` 校验能力并安全解包到运行时插件根目录.

流程：``verify_archive``（条目安全 / 校验和 / sbom / 清单 / 可选 Ed25519 签名）→
临时目录解包（``files/`` 路径防穿越）→ 清单宿主 / SDK 兼容校验 → 原子替换
``<root>/<package_id>/``（旧目录移入 ``<root>/.history/<package_id>/`` 保留最近两份供回滚）。
任何前置失败都不触碰目标目录。

问题码沿用统一包协议：归档损坏 / 清单非法 ``XADM-PKG-401``、校验和不一致 ``402``、
签名失败 ``403``、目标冲突 / 写入失败 ``409``。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION
from common.utils import get_logger
from devtools.services import trust_store
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)
from devtools.services.plugin_runtime_history import archive_target, prune_history
from devtools.services.plugin_runtime_store import problem_dict, read_state_for, safe_problem, write_state_for

from .xadmin_cli.package_archive import FILES_PREFIX, MANIFEST_ENTRY

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager

logger = get_logger(__name__)

#: 可信公钥来源：映射 / 可信公钥目录 / 基线目录 / 缺省（读 ``<BASE_DIR>/extensions/trusted_keys``）
TrustedKeysArg = Mapping[str, Any] | str | Path | None


@dataclass(frozen=True)
class ArchiveInstallResult:
    """归档安装结果（``ok=False`` 时 ``problems`` 给出问题码与说明）。"""

    ok: bool
    package_id: str = ""
    version: str = ""
    path: str = ""
    problems: tuple[Problem, ...] = ()


def _safe_relative(name: str) -> bool:
    if not name or name.startswith("/") or "\\" in name:
        return False
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if len(parts[0]) == 2 and parts[0][1] == ":":
        return False
    return True


def _fail(
    problems: list[Problem], package_id: str = "", version: str = "", archive_path: str = ""
) -> ArchiveInstallResult:
    for index, problem in enumerate(problems):
        if not problem.path and archive_path:
            problems[index] = Problem(
                code=problem.code,
                message=problem.message,
                package=problem.package or package_id,
                module=problem.module,
                path=archive_path,
            )
    return ArchiveInstallResult(
        ok=False,
        package_id=package_id,
        version=version,
        path="",
        problems=tuple(problems),
    )


def _cleanup_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _read_archive_members(archive_path: Path) -> tuple[dict[str, bytes] | None, Problem | None]:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members: dict[str, bytes] = {}
            for info in archive.infolist():
                name = info.filename
                if info.is_dir():
                    continue
                if name == MANIFEST_ENTRY or name.startswith(FILES_PREFIX):
                    members[name] = archive.read(info)
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError, zipfile.LargeZipFile) as exc:
        return None, Problem(code="XADM-PKG-401", message=f"读取归档失败：{exc}", path=str(archive_path))
    if MANIFEST_ENTRY not in members:
        return None, Problem(code="XADM-PKG-401", message="归档缺少 manifest.json", path=str(archive_path))
    return members, None


def _write_members(members: dict[str, bytes], temp_root: Path, archive_path: str) -> Problem | None:
    for name, data in members.items():
        if not name.startswith(FILES_PREFIX):
            continue
        relative = name[len(FILES_PREFIX) :]
        if not _safe_relative(relative):
            return Problem(code="XADM-PKG-401", message=f"归档包含非法条目：{name!r}", path=archive_path)
        target = temp_root / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            return Problem(code="XADM-PKG-409", message=f"解包文件失败：{exc}", path=archive_path)
    try:
        (temp_root / MANIFEST_FILENAME).write_bytes(members[MANIFEST_ENTRY])
    except OSError as exc:
        return Problem(code="XADM-PKG-409", message=f"写入清单失败：{exc}", path=archive_path)
    return None


def _validate_extracted(temp_root: Path, archive_path: str, package_id: str) -> tuple[str, str, Problem | None]:
    try:
        manifest = load_package_manifest(temp_root)
    except (PackageManifestError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "") or "XADM-PKG-401"
        return "", "", Problem(code=code, message=f"归档清单非法：{exc}", package=package_id, path=archive_path)
    if manifest.id != package_id:
        return (
            manifest.id,
            manifest.version,
            Problem(
                code="XADM-PKG-401",
                message=f"归档清单 id 不一致：manifest.json={package_id} / xadmin.json={manifest.id}",
                package=package_id,
                path=archive_path,
            ),
        )
    problems = validate_package_manifest(
        manifest,
        host_version=host_version(),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    if problems:
        first = problems[0]
        message = "；".join(f"[{item.code}] {item.message}" for item in problems)
        return (
            manifest.id,
            manifest.version,
            Problem(code=first.code, message=f"归档清单校验失败：{message}", package=manifest.id, path=archive_path),
        )
    return manifest.id, manifest.version, None


def _current_version(target_dir: Path) -> str:
    try:
        return load_package_manifest(target_dir).version
    except (PackageManifestError, OSError, ValueError):
        return ""


def _replace_target(
    temp_root: Path, target_dir: Path, root: Path, package_id: str, archive_path: str
) -> Problem | None:
    backup: Path | None = None
    try:
        if target_dir.exists():
            if not target_dir.is_dir():
                return Problem(
                    code="XADM-PKG-409",
                    message=f"目标路径已存在且不是目录：{target_dir}",
                    package=package_id,
                    path=str(target_dir),
                )
            backup = archive_target(root, target_dir, package_id, _current_version(target_dir))
        os.replace(temp_root, target_dir)
    except OSError as exc:
        if backup is not None and backup.exists() and not target_dir.exists():
            try:
                os.replace(backup, target_dir)
            except OSError:
                pass
        return Problem(
            code="XADM-PKG-409",
            message=f"替换插件目录失败：{exc}",
            package=package_id,
            path=archive_path,
        )
    if backup is not None:
        prune_history(root, package_id)
    return None


def _record_archive_audit(action: str, result: ArchiveInstallResult, payload: dict[str, Any]) -> None:
    """可选持久化审计：``plugin_audit`` 缺失或写入失败都不阻断安装 / 升级主流程。"""

    try:
        from devtools.services.plugin_audit import record_plugin_audit
    except ImportError:
        return
    if not callable(record_plugin_audit):
        return
    detail = {
        "ok": bool(payload.get("ok")),
        "path": str(payload.get("path") or ""),
        "problems": list(payload.get("problems") or []),
    }
    try:
        record_plugin_audit(
            action=action,
            package_id=result.package_id or str(payload.get("package_id") or ""),
            version=result.version or str(payload.get("version") or ""),
            error=str(payload.get("error") or ""),
            detail=detail,
        )
    except Exception as exc:  # noqa: BLE001 审计记录失败不得阻断安装 / 升级主流程
        logger.warning("运行时插件归档操作审计写入失败：%s", exc)


def install_archive_files(
    archive_path: Path,
    root: Path,
    *,
    key_path: Path | None = None,
    overwrite: bool = False,
    trusted_keys: TrustedKeysArg = None,
    policy: str | None = None,
) -> ArchiveInstallResult:
    """校验并解包归档到 ``<root>/<package_id>/``（不触碰状态文件与运行时管理器）。

    验签优先用 ``key_path``；否则用 ``trusted_keys``（缺省读可信公钥目录）。
    ``policy`` 缺省读 ``XADMIN_PACKAGE_SIGNATURE_POLICY``（未设置时 ``allow-unsigned``）。
    """

    archive = Path(archive_path)
    archive_text = str(archive)
    if not archive.is_file():
        return _fail(
            [Problem(code="XADM-PKG-401", message=f"归档不存在：{archive}", path=archive_text)],
            archive_path=archive_text,
        )
    resolved_policy = policy if policy is not None else trust_store.package_signature_policy()
    verified = trust_store.verify_archive_with_trust(
        archive,
        policy=resolved_policy,
        key_path=key_path,
        trusted_keys=trusted_keys,
    )
    if verified.problems:
        return _fail(list(verified.problems), verified.package_id, verified.version, archive_text)
    members, read_problem = _read_archive_members(archive)
    if members is None:
        return _fail([read_problem] if read_problem else [], verified.package_id, verified.version, archive_text)
    with ExitStack() as stack:
        try:
            stack.enter_context(control_plane_lock(owner=f"install:{verified.package_id}"))
        except ControlPlaneBusyError as exc:
            problem = control_plane_problem(exc, verified.package_id)
            return _fail([problem], verified.package_id, verified.version, archive_text)
        base = Path(root)
        try:
            base.mkdir(parents=True, exist_ok=True)
            temp_root = Path(tempfile.mkdtemp(prefix=".install-", dir=str(base)))
        except OSError as exc:
            return _fail(
                [Problem(code="XADM-PKG-409", message=f"创建临时目录失败：{exc}", path=str(base))],
                verified.package_id,
                verified.version,
                archive_text,
            )
        try:
            write_problem = _write_members(members, temp_root, archive_text)
            if write_problem is not None:
                return _fail([write_problem], verified.package_id, verified.version, archive_text)
            package_id, version, manifest_problem = _validate_extracted(temp_root, archive_text, verified.package_id)
            if manifest_problem is not None:
                return _fail(
                    [manifest_problem], package_id or verified.package_id, version or verified.version, archive_text
                )
            target_dir = base / package_id
            if target_dir.exists() and not overwrite:
                return _fail(
                    [
                        Problem(
                            code="XADM-PKG-409",
                            message=f"插件已存在：{target_dir}（覆盖请使用 --force 或 overwrite=True）",
                            package=package_id,
                            path=str(target_dir),
                        )
                    ],
                    package_id,
                    version,
                    archive_text,
                )
            swap_problem = _replace_target(temp_root, target_dir, base, package_id, archive_text)
            if swap_problem is not None:
                return _fail([swap_problem], package_id, version, archive_text)
            return ArchiveInstallResult(ok=True, package_id=package_id, version=version, path=str(target_dir))
        finally:
            if temp_root.exists():
                _cleanup_dir(temp_root)


class RuntimeArchiveMixin:
    """归档安装 / 升级（宿主 mixin：落盘到运行时根并保留启用状态、触发同步 / 重载）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _sync_problems: list[Problem]
    _order: tuple[str, ...]
    state_backend: str

    if TYPE_CHECKING:

        def sync(self) -> dict[str, Any]: ...

        def _list_plugins_locked(self) -> list[dict[str, Any]]: ...

    def _archive_payload_locked(
        self,
        action: str,
        result: ArchiveInstallResult,
        *,
        plugin: dict[str, Any] | None = None,
        error: str = "",
        problem: Problem | None = None,
        ok: bool | None = None,
    ) -> dict[str, Any]:
        plugins = self._list_plugins_locked()
        if plugin is not None:
            plugins = [plugin if item["id"] == plugin["id"] else item for item in plugins]
        problems = [problem_dict(problem)] if problem is not None else []
        plugin_error = plugin["error"] if plugin is not None else ""
        success = (not plugin_error and problem is None) if ok is None else ok
        return {
            "ok": success,
            "action": action,
            "package_id": result.package_id,
            "version": result.version,
            "path": result.path,
            "enabled": plugin["enabled"] if plugin is not None else False,
            "plugin": plugin,
            "error": error or plugin_error or (problem.message if problem is not None else ""),
            "problems": problems,
            "order": list(self._order),
            "plugins": plugins,
        }

    def _refresh_after_replace_locked(
        self,
        package_id: str,
        previous_status: Any,
        previous_version: str,
        new_version: str,
    ) -> Problem | None:
        status = self._manager.get(package_id)
        if status is None or previous_status is None or previous_version != new_version:
            return None
        try:
            self._manager.reload(package_id)
        except Exception as exc:  # noqa: BLE001 替换源码后重载失败转问题记录
            return safe_problem(package_id, exc)
        return None

    def _install_archive_locked(
        self,
        archive_path: Path,
        *,
        enable: bool | None,
        overwrite: bool,
        upgrade: bool,
        key_path: Path | None,
        trusted_keys: TrustedKeysArg = None,
        policy: str | None = None,
    ) -> dict[str, Any]:
        action = "upgrade" if upgrade else "install"
        result = install_archive_files(
            archive_path,
            self._root,
            key_path=key_path,
            overwrite=overwrite,
            trusted_keys=trusted_keys,
            policy=policy,
        )
        if not result.ok:
            payload = self._archive_payload_locked(
                action,
                result,
                error=result.problems[0].message if result.problems else "",
                ok=False,
            )
            payload["problems"] = [problem_dict(item) for item in result.problems]
            _record_archive_audit(action, result, payload)
            return payload
        package_id = result.package_id
        previous_status = self._manager.get(package_id)
        previous_version = previous_status.version if previous_status is not None else ""
        previous_enabled = read_state_for(self._root, self.state_backend)["enabled"]
        if enable and package_id not in previous_enabled:
            try:
                write_state_for(self._root, [*previous_enabled, package_id], self.state_backend)
            except Exception as exc:  # noqa: BLE001 状态写入失败统一转 XADM-PKG-409
                problem = Problem(code="XADM-PKG-409", message=f"写入状态失败：{exc}", package=package_id)
                payload = self._archive_payload_locked(action, result, problem=problem, ok=False)
                _record_archive_audit(action, result, payload)
                return payload
        payload = self.sync()
        reload_error = self._refresh_after_replace_locked(package_id, previous_status, previous_version, result.version)
        plugin = next((item for item in payload["plugins"] if item["id"] == package_id), None)
        failed = reload_error is not None or plugin is None or bool(plugin["error"])
        if failed and enable and package_id not in previous_enabled:
            try:
                write_state_for(self._root, previous_enabled, self.state_backend)
            except Exception:  # noqa: BLE001 回滚状态失败仅忽略
                pass
            try:
                self.sync()
            except Exception:  # noqa: BLE001 回滚后的状态对账失败仅记录
                pass
        if reload_error is not None:
            self._sync_problems.append(reload_error)
            if plugin is not None:
                plugin["error"] = "; ".join(filter(None, [plugin["error"], reload_error.message]))
        payload = self._archive_payload_locked(
            action,
            result,
            plugin=plugin,
            error=reload_error.message if reload_error is not None else "",
            ok=not failed,
        )
        _record_archive_audit(action, result, payload)
        return payload

    def install_archive(
        self,
        archive_path: str | Path,
        *,
        enable: bool = False,
        overwrite: bool = False,
        key_path: str | Path | None = None,
        trusted_keys: TrustedKeysArg = None,
        policy: str | None = None,
    ) -> dict[str, Any]:
        """校验并安装 ``.xadminpkg`` 到 ``<root>/<package_id>/``；``enable=True`` 时同时启用。"""

        with self._lock:
            key = Path(key_path) if key_path else None
            return self._install_archive_locked(
                Path(archive_path),
                enable=enable,
                overwrite=overwrite,
                upgrade=False,
                key_path=key,
                trusted_keys=trusted_keys,
                policy=policy,
            )

    def upgrade_archive(
        self,
        archive_path: str | Path,
        *,
        overwrite: bool = True,
        key_path: str | Path | None = None,
        trusted_keys: TrustedKeysArg = None,
        policy: str | None = None,
    ) -> dict[str, Any]:
        """升级归档：覆盖落盘并保留原启用状态，触发管理器热更新 / 重载。"""

        with self._lock:
            key = Path(key_path) if key_path else None
            return self._install_archive_locked(
                Path(archive_path),
                enable=None,
                overwrite=overwrite,
                upgrade=True,
                key_path=key,
                trusted_keys=trusted_keys,
                policy=policy,
            )
