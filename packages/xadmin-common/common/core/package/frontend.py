#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包清单前端声明（``frontend`` / ``modules[].frontend``）的解析与字段校验。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .models import ModuleDeclaration, ModuleFrontendDeclaration, PackageManifestError

MODULE_FRONTEND_KEYS = frozenset({"views", "api", "i18n"})
_FRONTEND_GLOB_PATTERN = re.compile(r"^[A-Za-z0-9_./*?-]+$")
_I18N_NAMESPACE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _text_list(container: dict[str, Any], key: str, path: Path, context: str) -> tuple[str, ...]:
    value = container.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise PackageManifestError(f"{path} 的 {context}.{key} 必须是字符串数组", "XADM-PKG-102")
    return tuple(item.strip() for item in value)


def parse_module_frontend(item: dict[str, Any], context: str, path: Path) -> ModuleFrontendDeclaration:
    """解析 ``modules[i].frontend``（缺失或 null 视为空声明，未知字段拒收）。"""

    value = item.get("frontend")
    if value is None:
        return ModuleFrontendDeclaration()
    if not isinstance(value, dict):
        raise PackageManifestError(f"{path} 的 {context}.frontend 必须是 JSON 对象", "XADM-PKG-102")
    unknown = sorted(set(value) - MODULE_FRONTEND_KEYS)
    if unknown:
        raise PackageManifestError(
            f"{path} 的 {context}.frontend 包含未知字段：{'、'.join(unknown)}",
            "XADM-PKG-102",
        )
    nested = f"{context}.frontend"
    return ModuleFrontendDeclaration(
        views=_text_list(value, "views", path, nested),
        api=_text_list(value, "api", path, nested),
        i18n=_text_list(value, "i18n", path, nested),
    )


def _safe_glob(value: str) -> bool:
    if not value or not _FRONTEND_GLOB_PATTERN.match(value):
        return False
    return not (value.startswith("/") or value.startswith("..") or ".." in value or "//" in value or "***" in value)


def validate_module_frontend(module: ModuleDeclaration, add: Any) -> None:
    """校验模块前端贡献：views/api 归属 glob 安全相对且 i18n 命名空间合法唯一。"""

    frontend = module.frontend
    for kind, patterns in (("views", frontend.views), ("api", frontend.api)):
        for pattern in patterns:
            if not _safe_glob(pattern):
                add(
                    "XADM-PKG-105",
                    f"模块 {module.id} 的 frontend.{kind} 路径 {pattern!r} 必须是安全的相对 glob",
                    module=module.id,
                )
    seen: set[str] = set()
    for namespace in frontend.i18n:
        if not _I18N_NAMESPACE_PATTERN.match(namespace):
            add(
                "XADM-PKG-103",
                f"模块 {module.id} 的 frontend.i18n 命名空间 {namespace!r} 不合法",
                module=module.id,
            )
        elif namespace in seen:
            add(
                "XADM-PKG-103",
                f"模块 {module.id} 重复声明 frontend.i18n 命名空间 {namespace!r}",
                module=module.id,
            )
        seen.add(namespace)
