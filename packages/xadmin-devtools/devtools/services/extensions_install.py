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
from devtools.services import trust_store
from devtools.services.extensions_package import (
    ExtensionVerifyResult,
    _problem,
    verify_built_extension,
)
from devtools.services.extensions_store import (
    EXTENSION_ID_PATTERN,
    EXTENSION_MANIFEST_FILENAME,
    EXTENSION_VERSION_PATTERN,
)
from devtools.services.extensions_trust import (
    SIGNATURE_FIELD,
    TRUSTED_KEYS_DIR_NAME,
    is_manifest_trusted,
    load_trusted_keys_from_dir,
    signature_status,
)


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
) -> ExtensionInstallResult:
    """先校验构建产物，再原子复制到 ``<extensions_dir>/<id>/<version>/``（已存在需 ``force``）。"""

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
        warnings=verified.warnings,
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
    id_dir = root / extension_id
    if id_dir.is_symlink():
        return _remove_failure(extension_id, str(version or ""), id_dir, "XADM-PKG-401", f"拒绝移除符号链接：{id_dir}")
    if version is None:
        if not id_dir.is_dir():
            return _remove_failure(extension_id, "", id_dir, "XADM-PKG-301", f"未找到 runtime 扩展：{extension_id}")
        return _remove_tree(id_dir, extension_id, "")
    if not isinstance(version, str) or not EXTENSION_VERSION_PATTERN.match(version):
        return _remove_failure(extension_id, str(version), id_dir / str(version), "XADM-PKG-401", "扩展版本号不合法")
    version_dir = id_dir / version
    if version_dir.is_symlink():
        return _remove_failure(extension_id, version, version_dir, "XADM-PKG-401", f"拒绝移除符号链接：{version_dir}")
    if version_dir.is_dir():
        result = _remove_tree(version_dir, extension_id, version)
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
        extension_id, version, version_dir, "XADM-PKG-301", f"未找到 runtime 扩展：{extension_id}@{version}"
    )


def _installed_trusted_keys(root: Path) -> dict[str, Any]:
    local = root / TRUSTED_KEYS_DIR_NAME
    if local.is_dir():
        return load_trusted_keys_from_dir(local)
    return trust_store.trusted_keys(None)


def _manifest_candidates(root: Path) -> list[tuple[Path, str, str, str]]:
    candidates: list[tuple[Path, str, str, str]] = []
    for manifest_path in root.glob(f"*/{EXTENSION_MANIFEST_FILENAME}"):
        if manifest_path.is_file():
            candidates.append((manifest_path, manifest_path.parent.name, "", "flat"))
    for manifest_path in root.glob(f"*/*/{EXTENSION_MANIFEST_FILENAME}"):
        if manifest_path.is_file():
            candidates.append((manifest_path, manifest_path.parent.parent.name, manifest_path.parent.name, "versioned"))
    return candidates


def list_installed_extensions(extensions_dir: str | Path, *, policy: str | None = None) -> list[dict[str, Any]]:
    """扫描扩展目录（版本化 + 一级兼容布局），返回 id / 版本 / 路径 / 信任状态清单。"""

    root = Path(extensions_dir).expanduser()
    if not root.is_dir():
        return []
    keys = _installed_trusted_keys(root)
    resolved_policy = (
        trust_store.normalize_signature_policy(policy) if policy is not None else trust_store.package_signature_policy()
    )
    entries: list[dict[str, Any]] = []
    for manifest_path, fallback_id, fallback_version, layout in _manifest_candidates(root):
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
                "id": raw_id if isinstance(raw_id, str) else fallback_id,
                "version": raw_version if isinstance(raw_version, str) else fallback_version,
                "path": str(manifest_path.parent),
                "manifest_path": str(manifest_path),
                "layout": layout,
                "trust": signature_status(data, keys),
                "trusted": is_manifest_trusted(data, keys, policy=resolved_policy),
                "signed": SIGNATURE_FIELD in data,
            }
        )
    entries.sort(key=lambda item: (str(item["id"]), str(item["version"]), str(item["path"])))
    return entries
