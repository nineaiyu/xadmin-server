#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件归档安装：复用 ``.xadminpkg`` 校验能力并安全解包到运行时插件根目录.

流程：``verify_archive``（条目安全 / 校验和 / sbom / 清单 / 可选 Ed25519 签名）→
临时目录解包（``files/`` 路径防穿越）→ 清单宿主 / SDK 兼容校验 → 原子替换
``<root>/<package_id>/``（旧目录移入 ``<root>/.history/<package_id>/`` 供回滚），
落位后记录安装记录（信任等级 / 签名算法 / 签发者 keyId / 归档 sha256）。
DB 控制面写锁之外再取 ``<root>/.control-plane/install-<id>.lock`` 文件锁，保证文件状态
后端下的跨进程安装互斥。问题码沿用统一包协议。
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import Problem
from common.core.plugin.lifecycle import PluginState
from common.utils import get_logger
from devtools.services import trust_store
from devtools.services.plugin_control_plane import (
    _record_archive_audit,
    archive_install_metadata,
    get_installation,
    record_archive_install,
)
from devtools.services.plugin_runtime_activation import bump_control_generation
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
)
from devtools.services.plugin_runtime_lease import archive_install_file_lock
from devtools.services.plugin_runtime_store import problem_dict, read_state_for, safe_problem, write_state_for

from .plugin_runtime_actor import with_actor
from .plugin_runtime_archive_io import (
    ArchiveInstallResult as ArchiveInstallResult,
)
from .plugin_runtime_archive_io import (
    cleanup_dir as _cleanup_dir,
)
from .plugin_runtime_archive_io import (
    fail_archive as _fail,
)
from .plugin_runtime_archive_io import (
    prune_archive_artifacts as _prune_archive_artifacts,
)
from .plugin_runtime_archive_io import (
    read_archive_members as _read_archive_members,
)
from .plugin_runtime_archive_io import (
    replace_target as _replace_target,
)
from .plugin_runtime_archive_io import (
    rollback_backend,
    target_conflict,
)
from .plugin_runtime_archive_io import (
    store_archive_artifact as _store_archive_artifact,
)
from .plugin_runtime_archive_io import (
    success_archive_result as _success_result,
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


def _enter_install_locks(
    stack: ExitStack, base: Path, package_id: str, archive_text: str
) -> tuple[bool, list[Problem]]:
    """进入控制面写锁 + 跨进程文件锁；成功返回 ``(True, [])``，失败返回 ``(False, problems)``。"""

    try:
        stack.enter_context(control_plane_lock(owner=f"install:{package_id}"))
        stack.enter_context(archive_install_file_lock(base, package_id))
    except ControlPlaneBusyError as exc:
        return False, [control_plane_problem(exc, package_id)]
    except OSError as exc:
        return False, [Problem(code="XADM-PKG-409", message=f"获取安装互斥锁失败：{exc}", path=archive_text)]
    return True, []


def _create_staging_dir(base: Path, archive_text: str) -> tuple[Path | None, Problem | None]:
    """创建运行时根与安装临时目录；失败返回结构化问题。"""

    try:
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=".install-", dir=str(base))), None
    except OSError as exc:
        return None, Problem(code="XADM-PKG-409", message=f"创建临时目录失败：{exc}", path=archive_text)


def _store_and_install_frontend(
    package_id: str,
    version: str,
    target_dir: Path,
    backup: Path | None,
    archive: Path,
    metadata: dict[str, Any],
    frontend: FrontendArchive,
    *,
    record_installation: bool,
    extensions_dir: str | Path | None,
    archive_text: str,
) -> tuple[FrontendArchive, list[Problem]]:
    """写入制品锚点并联动安装前端扩展；任一失败回滚后端目录并返回问题."""

    artifact_sha = metadata["artifact_sha256"]
    artifact_was_present = False
    if record_installation:
        from devtools.services.plugin_artifact_store import (
            delete_package_artifacts,
            get_package_artifact_record,
        )

        artifact_was_present = get_package_artifact_record(package_id, artifact_sha) is not None
        artifact_problem = _store_archive_artifact(package_id, version, artifact_sha, archive)
        if artifact_problem is not None:
            rollback_backend(target_dir, backup)
            return frontend, [artifact_problem]
    updated, frontend_problems = install_archive_frontend(
        frontend, extensions_dir=extensions_dir, target_dir=target_dir, backup=backup
    )
    if frontend_problems:
        if record_installation and not artifact_was_present:
            delete_package_artifacts(package_id, artifact_sha)
        return updated, frontend_problems
    return updated, []


def _record_archived_installation(
    package_id: str,
    version: str,
    target_dir: Path,
    metadata: dict[str, Any],
    frontend: FrontendArchive,
    record_installation: bool,
) -> str:
    """写安装记录并清理旧制品，返回替换前版本（供前端失败恢复启用态的收敛参考）."""

    installed_before = get_installation(package_id)
    previous_version = str(installed_before.get("version") or "") if installed_before else ""
    if record_installation:
        record_archive_install(
            package_id,
            version,
            str(target_dir),
            trust_level=metadata["trust_level"],
            signature_algorithm=metadata["signature_algorithm"],
            signer_key_id=metadata.get("signer_key_id"),
            artifact_sha256=metadata["artifact_sha256"],
            frontend_id=frontend.extension_id,
            frontend_version=frontend.version,
            extensions_dir=frontend.extensions_dir,
        )
        _prune_archive_artifacts(package_id, metadata["artifact_sha256"])
    return previous_version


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
    ``policy`` 缺省读 ``XADMIN_PACKAGE_SIGNATURE_POLICY``（按环境变量 → 同名 settings →
    pytest / ``DEBUG`` 为 ``allow-unsigned`` → 生产与独立脚本 ``signed-only`` 解析）。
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
    base = Path(root)
    with ExitStack() as stack:
        locked, lock_problems = _enter_install_locks(stack, base, verified.package_id, archive_text)
        if not locked:
            return _fail(lock_problems, verified.package_id, verified.version, archive_text)
        temp_root, staging_problem = _create_staging_dir(base, archive_text)
        if temp_root is None or staging_problem is not None:
            return _fail(
                [staging_problem] if staging_problem is not None else [],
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
            frontend, frontend_problems = _store_and_install_frontend(
                package_id,
                version,
                target_dir,
                backup,
                archive,
                metadata,
                frontend,
                record_installation=record_installation,
                extensions_dir=extensions_dir,
                archive_text=archive_text,
            )
            if frontend_problems:
                return _fail(frontend_problems, package_id, version, archive_text)
            previous_version = _record_archived_installation(
                package_id, version, target_dir, metadata, frontend, record_installation
            )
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

        def sync(self, *, actor: Any = None) -> dict[str, Any]: ...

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
            "frontend_trust": result.frontend_trust,
            "frontend_trusted": result.frontend_trusted,
            "frontend_signer": result.frontend_signer,
            "extensions_dir": result.extensions_dir,
            "signer_key_id": result.signer_key_id,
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
        actor: Any = None,
    ) -> Problem | None:
        status = self._manager.get(package_id)
        if status is None or previous_status is None or previous_version != new_version:
            return None
        if status.state is not PluginState.ENABLED:
            return None
        try:
            self._manager.reload(package_id, **with_actor(actor))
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
        actor: Any = None,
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
            _record_archive_audit(action, result, payload, actor=actor)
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
                _record_archive_audit(action, result, payload, actor=actor)
                return payload
        version_changed = bool(previous_version) and result.version != previous_version
        if version_changed and (upgrade or overwrite):
            bump_control_generation(package_id)
            self._activation_checked.pop(package_id, None)
            self._activated_ids.discard(package_id)
        self._force_integrity_promote.add(package_id)
        try:
            payload = self.sync(actor=actor)
        finally:
            self._force_integrity_promote.discard(package_id)
        reload_error = self._refresh_after_replace_locked(
            package_id, previous_status, previous_version, result.version, actor=actor
        )
        plugin = next((item for item in payload["plugins"] if item["id"] == package_id), None)
        failed = reload_error is not None or plugin is None or bool(plugin["error"])
        if failed and enable and package_id not in previous_enabled:
            try:
                write_state_for(self._root, previous_enabled, self.state_backend)
            except Exception:  # noqa: BLE001 回滚状态失败仅忽略
                pass
            try:
                self.sync(actor=actor)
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
        _record_archive_audit(action, result, payload, actor=actor)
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
        actor: Any = None,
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
                actor=actor,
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
        actor: Any = None,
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
                actor=actor,
            )
