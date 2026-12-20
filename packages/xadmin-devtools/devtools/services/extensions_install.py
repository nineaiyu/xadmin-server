#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展离线产物安装、移除与已安装清单（纯文件系统，不访问数据库）.

安装前先复用 :func:`extensions_package.verify_built_extension` 完成清单 / 哈希 / 签名校验，
再以临时目录 + ``os.replace`` 原子复制到 ``<extensions_dir>/<id>/<version>/``；同版本已存在
需显式 ``force``。移除支持指定版本或整个 id（兼容一级平铺布局）；清单列出两种布局的
id / 版本 / 路径 / 信任状态。

问题码沿用统一包协议：非法 id / 版本 ``XADM-PKG-401``、目标冲突 / 写入失败 ``409``、
未找到 ``301``。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.core.package import Problem
from common.utils import get_logger
from devtools.services import trust_store
from devtools.services.extensions_layout import (
    EXTENSION_MANIFEST_FILENAME,
    flat_dir,
    iter_manifest_candidates,
    version_dir,
)
from devtools.services.extensions_package import (
    ExtensionVerifyResult,
    _problem,
    verify_built_extension,
)
from devtools.services.extensions_store import (
    EXTENSION_ID_PATTERN,
    EXTENSION_VERSION_PATTERN,
)
from devtools.services.extensions_trust import (
    SIGNATURE_FIELD,
    is_manifest_trusted,
    load_trusted_keys_for,
    signature_status,
)

logger = get_logger(__name__)

#: 同版本 --force 覆盖告警（客户端 immutable 缓存不失效）
OVERWRITE_WARNING = "同版本覆盖安装：版本号未变，已缓存该版本的客户端可能继续使用旧内容；建议升级版本号"
#: 受统一包托管的前端扩展拒绝独立覆盖 / 移除（问题码沿用扩展托管域 428 语义）
FRONTEND_MANAGED_CODE = "XADM-PKG-428"


@dataclass(frozen=True)
class ExtensionInstallResult:
    """扩展安装结果（先校验再原子复制到 ``<extensions_dir>/<id>/<version>/``）。"""

    ok: bool
    action: str
    extension_id: str
    version: str
    path: str
    manifest_path: str
    trust: str
    signed: bool
    policy: str
    warnings: tuple[str, ...]
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class ExtensionRemoveResult:
    """扩展移除结果（指定版本或整个 id；不存在返回 ``XADM-PKG-301``）。"""

    ok: bool
    action: str
    extension_id: str
    version: str
    path: str
    removed: tuple[str, ...]
    problems: tuple[Problem, ...]


def managed_frontend_owners(
    extension_id: str,
    version: str | None = None,
    *,
    extensions_dir: str | Path | None = None,
) -> list[str]:
    """查询锚定该前端扩展目录的后端统一包（安装记录 ``frontend_id`` / ``frontend_version``）."""

    extension_text = str(extension_id or "").strip()
    if not extension_text:
        return []
    try:
        from django.apps import apps as django_apps
        from django.conf import settings

        if not (settings.configured and django_apps.ready):
            return []
        from devtools.models import PackageInstallation

        queryset = PackageInstallation.objects.filter(frontend_id=extension_text)
        if version is not None:
            queryset = queryset.filter(frontend_version=str(version))
        rows = list(queryset.only("package_id", "frontend_id", "frontend_version", "extensions_dir"))
    except Exception as exc:  # noqa: BLE001 控制面不可用时不做托管拦截（保留纯文件系统语义）
        logger.debug("查询前端扩展托管归属失败（已忽略）：%s", exc)
        return []
    wanted_dir = None
    if extensions_dir is not None:
        try:
            wanted_dir = Path(extensions_dir).expanduser().resolve(strict=False)
        except OSError:
            wanted_dir = Path(extensions_dir).expanduser()
    owners: set[str] = set()
    for row in rows:
        if wanted_dir is not None:
            raw_dir = str(getattr(row, "extensions_dir", "") or "").strip()
            if raw_dir:
                try:
                    row_dir = Path(raw_dir).expanduser().resolve(strict=False)
                except OSError:
                    row_dir = Path(raw_dir).expanduser()
                if row_dir != wanted_dir:
                    continue
        owners.add(str(row.package_id))
    return sorted(owners)


def _managed_problem(extension_id: str, owners: list[str], path: Path) -> Problem:
    joined = "、".join(owners)
    return _problem(
        FRONTEND_MANAGED_CODE,
        f"该前端扩展由统一包 {joined} 托管，请重装或移除整个 .xadminpkg",
        package=extension_id,
        path=str(path),
    )


def _install_failure(verified: ExtensionVerifyResult, problem: Problem) -> ExtensionInstallResult:
    return ExtensionInstallResult(
        ok=False,
        action="install",
        extension_id=verified.extension_id,
        version=verified.version,
        path="",
        manifest_path=str(verified.manifest_path),
        trust=verified.trust,
        signed=verified.signed,
        policy=verified.policy,
        warnings=verified.warnings,
        problems=(problem,),
    )


def _copy_verified_files(verified: ExtensionVerifyResult, temp_dir: Path) -> None:
    manifest_bytes = verified.manifest_path.read_bytes()
    (temp_dir / EXTENSION_MANIFEST_FILENAME).write_bytes(manifest_bytes)
    for rel in sorted(verified.files):
        source = verified.built_dir / rel
        if source.is_symlink() or not source.is_file():
            raise OSError(f"源文件不可用：{rel}")
        target = temp_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())


def _resolve_install_target(verified: ExtensionVerifyResult, root: Path, force: bool) -> tuple[Path, Problem | None]:
    """解析安装目标目录并校验符号链接 / 同版本冲突，返回 ``(target, problem)``。"""

    id_dir = root / verified.extension_id
    target = id_dir / verified.version
    if id_dir.is_symlink():
        return target, _problem(
            "XADM-PKG-409", f"目标目录是符号链接：{id_dir}", package=verified.extension_id, path=str(id_dir)
        )
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir():
            return target, _problem(
                "XADM-PKG-409",
                f"目标路径已存在且不是普通目录：{target}",
                package=verified.extension_id,
                path=str(target),
            )
        if not force:
            return target, _problem(
                "XADM-PKG-409",
                f"扩展版本已存在：{target}（覆盖请使用 --force）",
                package=verified.extension_id,
                path=str(target),
            )
    return target, None


def install_built_extension(
    built_dir: str | Path,
    *,
    extensions_dir: str | Path,
    force: bool = False,
    trusted_keys: Any = None,
    policy: str | None = None,
    allow_managed_overwrite: bool = False,
) -> ExtensionInstallResult:
    """先校验构建产物，再原子复制到 ``<extensions_dir>/<id>/<version>/``（已存在需 ``force``）.

    受统一包完整性锚定的前端扩展目录拒绝独立覆盖（``XADM-PKG-428``），仅统一归档
    联动安装显式传 ``allow_managed_overwrite=True``。
    """

    verified = verify_built_extension(built_dir, trusted_keys=trusted_keys, policy=policy)
    if not verified.ok:
        return ExtensionInstallResult(
            ok=False,
            action="install",
            extension_id=verified.extension_id,
            version=verified.version,
            path="",
            manifest_path=str(verified.manifest_path),
            trust=verified.trust,
            signed=verified.signed,
            policy=verified.policy,
            warnings=verified.warnings,
            problems=verified.problems,
        )
    root = Path(extensions_dir).expanduser()
    target, conflict = _resolve_install_target(verified, root, force)
    if conflict is not None:
        return _install_failure(verified, conflict)
    if not allow_managed_overwrite:
        owners = managed_frontend_owners(verified.extension_id, verified.version, extensions_dir=root)
        if owners:
            return _install_failure(verified, _managed_problem(verified.extension_id, owners, target))
    overwrote = target.exists()
    warnings = list(verified.warnings)
    if force and overwrote:
        warnings.append(OVERWRITE_WARNING)
    try:
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix=".install-", dir=str(parent)))
    except OSError as exc:
        return _install_failure(
            verified,
            _problem("XADM-PKG-409", f"创建安装临时目录失败：{exc}", package=verified.extension_id, path=str(target)),
        )
    backup: Path | None = None
    try:
        _copy_verified_files(verified, temp_dir)
        if target.exists():
            backup = parent / f".backup-{verified.version}-{uuid.uuid4().hex}"
            os.replace(target, backup)
        os.replace(temp_dir, target)
    except OSError as exc:
        if backup is not None and backup.exists() and not target.exists():
            try:
                os.replace(backup, target)
            except OSError:
                pass
        return _install_failure(
            verified,
            _problem("XADM-PKG-409", f"写入扩展目录失败：{exc}", package=verified.extension_id, path=str(target)),
        )
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)
    return ExtensionInstallResult(
        ok=True,
        action="install",
        extension_id=verified.extension_id,
        version=verified.version,
        path=str(target),
        manifest_path=str(target / EXTENSION_MANIFEST_FILENAME),
        trust=verified.trust,
        signed=verified.signed,
        policy=verified.policy,
        warnings=tuple(warnings),
        problems=(),
    )


def _remove_failure(extension_id: str, version: str, path: Path, code: str, message: str) -> ExtensionRemoveResult:
    return ExtensionRemoveResult(
        ok=False,
        action="remove",
        extension_id=extension_id,
        version=version,
        path=str(path),
        removed=(),
        problems=(_problem(code, message, package=extension_id, path=str(path)),),
    )


def _remove_tree(path: Path, extension_id: str, version: str) -> ExtensionRemoveResult:
    try:
        shutil.rmtree(path)
    except OSError as exc:
        return _remove_failure(extension_id, version, path, "XADM-PKG-409", f"移除扩展目录失败：{exc}")
    return ExtensionRemoveResult(
        ok=True,
        action="remove",
        extension_id=extension_id,
        version=version,
        path=str(path),
        removed=(str(path),),
        problems=(),
    )


def remove_extension(
    extension_id: str,
    *,
    extensions_dir: str | Path,
    version: str | None = None,
) -> ExtensionRemoveResult:
    """移除指定版本或该 id 全部已安装扩展；不存在返回结构化 ``XADM-PKG-301``。"""

    if not isinstance(extension_id, str) or not EXTENSION_ID_PATTERN.match(extension_id):
        return _remove_failure(
            str(extension_id or ""), str(version or ""), Path(str(extensions_dir)), "XADM-PKG-401", "扩展 id 不合法"
        )
    root = Path(extensions_dir).expanduser()
    id_dir = flat_dir(root, extension_id)
    if id_dir.is_symlink():
        return _remove_failure(extension_id, str(version or ""), id_dir, "XADM-PKG-401", f"拒绝移除符号链接：{id_dir}")
    owners = managed_frontend_owners(extension_id, version, extensions_dir=root)
    if owners:
        target_path = version_dir(root, extension_id, str(version or "")) if version else id_dir
        return _remove_failure(
            extension_id,
            str(version or ""),
            target_path,
            FRONTEND_MANAGED_CODE,
            f"该前端扩展由统一包 {'、'.join(owners)} 托管，请重装或移除整个 .xadminpkg",
        )
    if version is None:
        if not id_dir.is_dir():
            return _remove_failure(extension_id, "", id_dir, "XADM-PKG-301", f"未找到 runtime 扩展：{extension_id}")
        return _remove_tree(id_dir, extension_id, "")
    if not isinstance(version, str) or not EXTENSION_VERSION_PATTERN.match(version):
        return _remove_failure(extension_id, str(version), id_dir / str(version), "XADM-PKG-401", "扩展版本号不合法")
    version_path = version_dir(root, extension_id, version)
    if version_path.is_symlink():
        return _remove_failure(extension_id, version, version_path, "XADM-PKG-401", f"拒绝移除符号链接：{version_path}")
    if version_path.is_dir():
        result = _remove_tree(version_path, extension_id, version)
        if result.ok and id_dir.is_dir() and not any(id_dir.iterdir()):
            try:
                id_dir.rmdir()
            except OSError:
                pass
        return result
    flat_manifest = id_dir / EXTENSION_MANIFEST_FILENAME
    if id_dir.is_dir() and flat_manifest.is_file():
        try:
            data = json.loads(flat_manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("version") == version:
            return _remove_tree(id_dir, extension_id, version)
    return _remove_failure(
        extension_id, version, version_path, "XADM-PKG-301", f"未找到 runtime 扩展：{extension_id}@{version}"
    )


def list_installed_extensions(
    extensions_dir: str | Path,
    *,
    policy: str | None = None,
    trusted_keys_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """扫描扩展目录（版本化 + 一级兼容布局），返回 id / 版本 / 路径 / 信任状态清单.

    可信公钥目录与托管 / 校验复用同一解析函数（默认 ``<BASE_DIR>/extensions/trusted_keys``）。
    """

    root = Path(extensions_dir).expanduser()
    if not root.is_dir():
        return []
    keys = load_trusted_keys_for(trusted_keys_dir)
    resolved_policy = (
        trust_store.normalize_signature_policy(policy) if policy is not None else trust_store.package_signature_policy()
    )
    entries: list[dict[str, Any]] = []
    for candidate in iter_manifest_candidates(root):
        manifest_path = candidate.manifest_path
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        raw_id = data.get("id")
        raw_version = data.get("version")
        entries.append(
            {
                "id": raw_id if isinstance(raw_id, str) else candidate.fallback_id,
                "version": raw_version if isinstance(raw_version, str) else candidate.fallback_version,
                "path": str(manifest_path.parent),
                "manifest_path": str(manifest_path),
                "layout": candidate.layout,
                "trust": signature_status(data, keys),
                "trusted": is_manifest_trusted(data, keys, policy=resolved_policy),
                "signed": SIGNATURE_FIELD in data,
            }
        )
    entries.sort(key=lambda item: (str(item["id"]), str(item["version"]), str(item["path"])))
    return entries
