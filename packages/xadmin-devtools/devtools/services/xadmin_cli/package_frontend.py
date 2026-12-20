#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``.xadminpkg`` 前端 runtime 扩展产物收集：按 ``frontend/`` 前缀纳入归档与校验。"""

from __future__ import annotations

import json
from pathlib import Path

from common.core.package import Problem

#: 归档内前端扩展产物条目前缀
FRONTEND_PREFIX = "frontend/"
#: 前端 runtime 扩展构建产物清单文件名
EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"


def _is_hidden(relative: str) -> bool:
    return any(part.startswith(".") for part in relative.split("/"))


def collect_frontend_files(frontend_dir: Path) -> tuple[list[tuple[str, bytes]], Problem | None]:
    """收集前端扩展构建产物并加上 ``frontend/`` 前缀（跳过符号链接 / 缓存 / 隐藏文件）。"""

    from .package_archive import _collect_files

    root = Path(frontend_dir).expanduser()
    problem_path = str(root)
    if not root.is_dir():
        return [], Problem(code="XADM-PKG-401", message=f"前端扩展目录不存在：{root}", path=problem_path)
    manifest_path = root / EXTENSION_MANIFEST_FILENAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return [], Problem(
            code="XADM-PKG-401",
            message=f"前端扩展目录缺少扩展清单 {EXTENSION_MANIFEST_FILENAME}：{root}",
            path=problem_path,
        )
    try:
        collected = _collect_files(root)
    except OSError as exc:
        return [], Problem(code="XADM-PKG-401", message=f"读取前端扩展目录失败：{exc}", path=problem_path)
    entries = [(f"{FRONTEND_PREFIX}{rel}", data) for rel, data in collected if rel != "" and not _is_hidden(rel)]
    entries.sort(key=lambda item: item[0])
    return entries, None


def validate_frontend_manifest(frontend_dir: Path, package_id: str) -> tuple[list[Problem], list[str]]:
    """统一归档构建前校验内层扩展清单签名策略（signed-only 拒绝未签名/未受信，allow-unsigned 告警）."""

    from devtools.services import trust_store
    from devtools.services.extensions_package import FRONTEND_SIGN_HINT
    from devtools.services.extensions_trust import SIGNATURE_FIELD, is_manifest_trusted

    inner_path = frontend_dir.expanduser() / "xadmin.extension.json"
    try:
        inner = json.loads(inner_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [
            Problem(
                code="XADM-PKG-401", message=f"前端扩展清单解析失败：{exc}", package=package_id, path=str(inner_path)
            )
        ], []
    if not isinstance(inner, dict):
        return [
            Problem(
                code="XADM-PKG-401", message="前端扩展清单必须是 JSON 对象", package=package_id, path=str(inner_path)
            )
        ], []
    policy = trust_store.package_signature_policy()
    signed = SIGNATURE_FIELD in inner
    trusted = is_manifest_trusted(inner, trust_store.trusted_keys(), policy=policy)
    if policy == trust_store.POLICY_SIGNED_ONLY and not trusted:
        message = "扩展清单签名校验失败" if signed else f"扩展清单未签名（签名策略 {policy}）"
        return [
            Problem(
                code="XADM-PKG-403",
                message=f"{message}；{FRONTEND_SIGN_HINT}",
                package=package_id,
                path=str(inner_path),
            )
        ], []
    warnings: list[str] = []
    if not trusted:
        warnings.append("前端扩展清单签名未通过可信公钥校验，安装时将按签名策略被拒（请签名或配置可信公钥）")
    elif not signed:
        warnings.append(
            "前端扩展清单未签名：当前允许未签名放行，但生产 signed-only 下该前端扩展不会进入索引"
            "（请用 xadmin-ext --sign-key 签名内层）"
        )
    return [], warnings
