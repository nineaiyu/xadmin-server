#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""第三方包归属查询：按包 id / app label / 模块 id / 权限 / 路由 / 契约名反查所属包与模块。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from common.core.package import PackageManifest, PackageRecord


def _match(package: str, version: str, kind: str, identifier: str, detail: str) -> dict[str, str]:
    return {"package": package, "version": version, "kind": kind, "id": identifier, "detail": detail}


def _module_matches(manifest: PackageManifest, module: Any, query: str) -> list[dict[str, str]]:
    matches: list[dict[str, str]] = []
    if module.id == query:
        label = module.name or module.id
        matches.append(_match(manifest.id, manifest.version, "module", module.id, f"模块 {module.id}（{label}）"))
    for permission in module.permissions:
        if query in permission:
            matches.append(
                _match(manifest.id, manifest.version, "module", module.id, f"模块 {module.id} 权限 {permission}")
            )
    fields = (("routes", module.routes), ("ws", module.ws), ("tasks", module.tasks), ("menus", module.menus))
    for field_name, values in fields:
        for value in values:
            if query in value:
                detail = f"模块 {module.id} 的 {field_name} 命中 {value}"
                matches.append(_match(manifest.id, manifest.version, "module", module.id, detail))
    return matches


def _contract_matches(manifest: PackageManifest, query: str) -> list[dict[str, str]]:
    matches: list[dict[str, str]] = []
    for label, refs in (("提供", manifest.contracts.provides), ("依赖", manifest.contracts.requires)):
        for ref in refs:
            if query in ref.name:
                detail = f"{label}契约 {ref.name}（版本 {ref.version}）"
                matches.append(_match(manifest.id, manifest.version, "contract", ref.name, detail))
    return matches


def find_package_matches(records: Sequence[PackageRecord], query: str) -> list[dict[str, str]]:
    """按包 id / app / 模块 / 权限 / 路由 / 契约反查匹配项。"""

    matches: list[dict[str, str]] = []
    if not query:
        return matches
    for record in records:
        manifest = record.manifest
        if manifest.id == query:
            matches.append(_match(manifest.id, manifest.version, "package", manifest.id, f"包 {manifest.id}"))
        for app in manifest.backend.apps:
            if app == query:
                matches.append(_match(manifest.id, manifest.version, "app", app, f"后端 app {app}"))
        for module in manifest.modules:
            matches.extend(_module_matches(manifest, module, query))
        matches.extend(_contract_matches(manifest, query))
        for permission in manifest.permissions:
            if query in permission:
                detail = f"包声明权限 {permission}"
                matches.append(_match(manifest.id, manifest.version, "permission", permission, detail))
    return matches
