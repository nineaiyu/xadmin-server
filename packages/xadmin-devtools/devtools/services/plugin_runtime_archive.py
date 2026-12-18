#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件归档安装：复用 ``.xadminpkg`` 校验能力并安全解包到运行时插件根目录.

流程：``verify_archive``（条目安全 / 校验和 / sbom / 清单 / 可选 Ed25519 签名）→
临时目录解包（``files/`` 路径防穿越）→ 清单宿主 / SDK 兼容校验 → 原子替换
``<root>/<package_id>/``（旧目录移入 ``<root>/.history/<package_id>/`` 供回滚），
落位后记录安装记录（信任等级 / 签名算法 / 归档 sha256）。问题码沿用统一包协议。
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import Problem
from common.core.plugin.lifecycle import PluginState
from common.utils import get_logger
from devtools.services import trust_store
from devtools.services.plugin_artifact_store import (
    DEFAULT_ARTIFACT_KEEP_COUNT,
    prune_package_artifacts,
    store_package_artifact,
)
from devtools.services.plugin_control_plane import (
    _record_archive_audit,
    archive_install_metadata,
    get_installation,
    record_archive_install,
    record_archive_install_failure,
)
from devtools.services.plugin_runtime_activation import bump_control_generation
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)
from devtools.services.plugin_runtime_store import problem_dict, read_state_for, safe_problem, write_state_for

from .plugin_runtime_archive_io import (
    cleanup_dir as _cleanup_dir,
)
from .plugin_runtime_archive_io import (
    read_archive_members as _read_archive_members,
)
from .plugin_runtime_archive_io import (
    replace_target as _replace_target,
)
from .plugin_runtime_archive_io import (
    target_conflict,
)
from .plugin_runtime_archive_io import (
    validate_extracted as _validate_extracted,
)
from .plugin_runtime_archive_io import (
    write_members as _write_members,
)
from .plugin_runtime_frontend_install import (
    FrontendArchive,
    install_archive_frontend,
    prepare_archive_frontend,
)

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
    previous_version: str = ""
    path: str = ""
    problems: tuple[Problem, ...] = ()
    trust_level: str = "unverified"
    artifact_sha256: str = ""
    signature_algorithm: str = ""
    frontend: bool = False
    frontend_id: str = ""
    frontend_version: str = ""
    extensions_dir: str = ""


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
    if package_id and problems:
        record_archive_install_failure(package_id, "；".join(item.message for item in problems))
    return ArchiveInstallResult(
        ok=False,
        package_id=package_id,
        version=version,
        path="",
        problems=tuple(problems),
    )


def _persist_archive_artifact(package_id: str, version: str, sha256: str, archive: Path) -> None:
    """归档落位成功后写入制品库并清理更早制品（保留最近 2 个，失败仅告警，不改变安装结果）。"""

    stored = store_package_artifact(package_id, version, sha256, archive)
    if stored is None:
        logger.warning(
            "归档制品未写入控制面制品库（可能超过大小上限或数据库不可用）：package=%s version=%s",
            package_id,
            version,
        )
        return
    pruned = prune_package_artifacts(package_id, sha256, keep_count=DEFAULT_ARTIFACT_KEEP_COUNT)
    if pruned:
        logger.info("清理旧插件制品完成：package=%s removed=%s", package_id, pruned)


def _success_result(
    package_id: str,
    version: str,
    target_dir: Path,
    metadata: dict[str, str],
    frontend: FrontendArchive,
    previous_version: str = "",
) -> ArchiveInstallResult:
    return ArchiveInstallResult(
        ok=True,
        package_id=package_id,
        version=version,
        previous_version=previous_version,
        path=str(target_dir),
        trust_level=metadata["trust_level"],
        artifact_sha256=metadata["artifact_sha256"],
        signature_algorithm=metadata["signature_algorithm"],
        frontend=frontend.temp_dir is not None,
        frontend_id=frontend.extension_id,
        frontend_version=frontend.version,
        extensions_dir=frontend.extensions_dir,
    )


def install_archive_files(
    archive_path: Path,
    root: Path,
    *,
    key_path: Path | None = None,
    overwrite: bool = False,
    trusted_keys: TrustedKeysArg = None,
    policy: str | None = None,
    extensions_dir: str | Path | None = None,
    record_installation: bool = True,
) -> ArchiveInstallResult:
    """校验并解包归档到 ``<root>/<package_id>/``（不触碰状态文件与运行时管理器）。

    验签优先用 ``key_path``；否则用 ``trusted_keys``（缺省读可信公钥目录）。
    ``policy`` 缺省读 ``XADMIN_PACKAGE_SIGNATURE_POLICY``（未设置时 ``allow-unsigned``）。
    归档含 ``frontend/`` 时，先校验前端扩展再落位后端，随后安装前端扩展；
    前端安装失败时把后端目录回滚到安装前状态。
    ``record_installation=False`` 用于多节点远端拉取：只落位代码与前端扩展，
    不重复写控制面安装记录与制品库。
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
    metadata = archive_install_metadata(archive, verified)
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
        frontend = FrontendArchive()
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
            conflict = target_conflict(target_dir, overwrite, package_id)
            if conflict is not None:
                return _fail([conflict], package_id, version, archive_text)
            frontend, frontend_problems = prepare_archive_frontend(
                members, archive_text, key_path=key_path, trusted_keys=trusted_keys
            )
            if frontend_problems:
                return _fail(frontend_problems, package_id, version, archive_text)
            swap_problem, backup = _replace_target(temp_root, target_dir, base, package_id, archive_text)
            if swap_problem is not None:
                return _fail([swap_problem], package_id, version, archive_text)
            frontend, frontend_problems = install_archive_frontend(
                frontend, extensions_dir=extensions_dir, target_dir=target_dir, backup=backup
            )
            if frontend_problems:
                return _fail(frontend_problems, package_id, version, archive_text)
            installed_before = get_installation(package_id)
            previous_version = str(installed_before.get("version") or "") if installed_before else ""
            if record_installation:
                record_archive_install(
                    package_id,
                    version,
                    str(target_dir),
                    trust_level=metadata["trust_level"],
                    signature_algorithm=metadata["signature_algorithm"],
                    artifact_sha256=metadata["artifact_sha256"],
                    frontend_id=frontend.extension_id,
                    frontend_version=frontend.version,
                    extensions_dir=frontend.extensions_dir,
                )
                _persist_archive_artifact(package_id, version, metadata["artifact_sha256"], archive)
            return _success_result(package_id, version, target_dir, metadata, frontend, previous_version)
        finally:
            if temp_root.exists():
                _cleanup_dir(temp_root)
            if frontend.temp_dir is not None:
                _cleanup_dir(frontend.temp_dir)


class RuntimeArchiveMixin:
    """归档安装 / 升级（宿主 mixin：落盘到运行时根并保留启用状态、触发同步 / 重载）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _sync_problems: list[Problem]
    _order: tuple[str, ...]
    state_backend: str

    if TYPE_CHECKING:
        _force_integrity_promote: set[str]
        _activation_checked: dict[str, int]
        _activated_ids: set[str]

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
            "frontend": result.frontend,
            "frontend_id": result.frontend_id,
            "frontend_version": result.frontend_version,
            "extensions_dir": result.extensions_dir,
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
        if status.state is not PluginState.ENABLED:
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
        extensions_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        action = "upgrade" if upgrade else "install"
        result = install_archive_files(
            archive_path,
            self._root,
            key_path=key_path,
            overwrite=overwrite,
            trusted_keys=trusted_keys,
            policy=policy,
            extensions_dir=extensions_dir,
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
        previous_version = result.previous_version or (previous_status.version if previous_status is not None else "")
        previous_enabled = read_state_for(self._root, self.state_backend)["enabled"]
        if enable and package_id not in previous_enabled:
            try:
                write_state_for(self._root, [*previous_enabled, package_id], self.state_backend)
            except Exception as exc:  # noqa: BLE001 状态写入失败统一转 XADM-PKG-409
                problem = Problem(code="XADM-PKG-409", message=f"写入状态失败：{exc}", package=package_id)
                payload = self._archive_payload_locked(action, result, problem=problem, ok=False)
                _record_archive_audit(action, result, payload)
                return payload
        version_changed = bool(previous_version) and result.version != previous_version
        if version_changed and (upgrade or overwrite):
            bump_control_generation(package_id)
            self._activation_checked.pop(package_id, None)
            self._activated_ids.discard(package_id)
        self._force_integrity_promote.add(package_id)
        try:
            payload = self.sync()
        finally:
            self._force_integrity_promote.discard(package_id)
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
        extensions_dir: str | Path | None = None,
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
                extensions_dir=extensions_dir,
            )

    def upgrade_archive(
        self,
        archive_path: str | Path,
        *,
        overwrite: bool = True,
        key_path: str | Path | None = None,
        trusted_keys: TrustedKeysArg = None,
        policy: str | None = None,
        extensions_dir: str | Path | None = None,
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
                extensions_dir=extensions_dir,
            )
