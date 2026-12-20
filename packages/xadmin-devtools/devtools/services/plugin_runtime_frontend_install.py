#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一归档前端扩展联动安装：解包 ``frontend/`` → 校验 → 安装与后端回滚."""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services import extensions_install, extensions_package, extensions_store, trust_store

from .extensions_trust import SIGNATURE_STATUS_TRUSTED
from .plugin_runtime_archive_io import rollback_backend, safe_relative
from .xadmin_cli.package_frontend import FRONTEND_PREFIX

#: 扩展清单文件名（与前端构建产物约定一致）
EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"
#: 内层清单未通过签名策略时的处置提示（安装与打包共用口径）
FRONTEND_SIGN_HINT = extensions_package.FRONTEND_SIGN_HINT


@dataclass(frozen=True)
class FrontendArchive:
    """归档内前端扩展的安装上下文（``temp_dir=None`` 表示归档不含前端）。"""

    temp_dir: Path | None = None
    keys: dict[str, Any] = field(default_factory=dict)
    extension_id: str = ""
    version: str = ""
    extensions_dir: str = ""
    trust: str = ""
    signer: str = ""
    policy: str = ""
    trusted: bool = False


def _extract_frontend(members: Mapping[str, bytes], archive_path: str) -> tuple[Path | None, Problem | None]:
    frontend_members = {name: data for name, data in members.items() if name.startswith(FRONTEND_PREFIX)}
    if not frontend_members:
        return None, None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix="xadminpkg-frontend-"))
    except OSError as exc:
        return None, Problem(code="XADM-PKG-409", message=f"创建前端临时目录失败：{exc}", path=archive_path)
    for name in sorted(frontend_members):
        relative = name[len(FRONTEND_PREFIX) :]
        if not safe_relative(relative):
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None, Problem(code="XADM-PKG-401", message=f"归档包含非法条目：{name!r}", path=archive_path)
        target = temp_dir / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(frontend_members[name])
        except OSError as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None, Problem(code="XADM-PKG-409", message=f"解包前端文件失败：{exc}", path=archive_path)
    return temp_dir, None


def _manifest_key_id(frontend_dir: Path) -> str:
    try:
        data = json.loads((frontend_dir / EXTENSION_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    signature = data.get("signature") if isinstance(data, dict) else None
    key_id = signature.get("keyId") if isinstance(signature, dict) else None
    return key_id if isinstance(key_id, str) else ""


def _frontend_keys(frontend_dir: Path, key_path: Path | None, trusted_keys: Any) -> dict[str, Any]:
    """解析前端清单验签公钥：缺省读可信公钥目录，传入单公钥时按键清单 keyId 注入。"""

    keys = dict(trust_store.trusted_keys(trusted_keys))
    if key_path is None:
        return keys
    key_id = _manifest_key_id(frontend_dir)
    if not key_id or key_id in keys:
        return keys
    try:
        keys[key_id] = trust_store.load_ed25519_public(Path(key_path))
    except trust_store.ArchiveKeyError:
        keys.pop(key_id, None)
    return keys


def prepare_archive_frontend(
    members: Mapping[str, bytes],
    archive_path: str,
    *,
    key_path: Path | None = None,
    trusted_keys: Any = None,
) -> tuple[FrontendArchive, list[Problem]]:
    """解包并校验归档前端扩展（在触碰后端目标目录之前调用）；失败时清理临时目录。"""

    temp_dir, problem = _extract_frontend(members, archive_path)
    if problem is not None:
        return FrontendArchive(), [problem]
    if temp_dir is None:
        return FrontendArchive(), []
    keys = _frontend_keys(temp_dir, key_path, trusted_keys)
    resolved_policy = trust_store.package_signature_policy()
    verified = extensions_package.verify_built_extension(temp_dir, trusted_keys=keys, policy=resolved_policy)
    if not verified.ok:
        shutil.rmtree(temp_dir, ignore_errors=True)
        problems = []
        for item in verified.problems:
            message = item.message
            if item.code == "XADM-PKG-403":
                message = f"{message}；{FRONTEND_SIGN_HINT}"
            problems.append(Problem(code=item.code, message=message, path=archive_path))
        return FrontendArchive(), problems
    context = FrontendArchive(
        temp_dir=temp_dir,
        keys=keys,
        extension_id=verified.extension_id,
        version=verified.version,
        trust=verified.trust,
        signer=_manifest_key_id(temp_dir),
        policy=resolved_policy,
        trusted=verified.signed and verified.trust == SIGNATURE_STATUS_TRUSTED,
    )
    return context, []


def install_archive_frontend(
    frontend: FrontendArchive,
    *,
    extensions_dir: str | Path | None,
    target_dir: Path,
    backup: Path | None,
) -> tuple[FrontendArchive, list[Problem]]:
    """安装前端扩展；失败时回滚后端插件目录并返回前端校验 / 安装问题。"""

    if frontend.temp_dir is None:
        return frontend, []
    root = Path(extensions_dir).expanduser() if extensions_dir is not None else extensions_store._extensions_root()
    policy = frontend.policy or trust_store.package_signature_policy()
    result = extensions_install.install_built_extension(
        frontend.temp_dir,
        extensions_dir=root,
        force=True,
        trusted_keys=frontend.keys,
        policy=policy,
        allow_managed_overwrite=True,
    )
    if not result.ok:
        rollback_backend(target_dir, backup)
        problems = [
            Problem(
                code=item.code,
                message=item.message,
                package=item.package or frontend.extension_id,
                path=item.path or str(root),
            )
            for item in result.problems
        ]
        if not problems:
            problems = [
                Problem(
                    code="XADM-PKG-409",
                    message="安装前端扩展失败",
                    package=frontend.extension_id,
                    path=str(root),
                )
            ]
        return frontend, problems
    updated = replace(
        frontend,
        extensions_dir=str(root),
        extension_id=result.extension_id,
        version=result.version,
    )
    return updated, []
