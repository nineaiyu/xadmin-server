#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场官方内置包只读投影（``discover_package_records()`` + 模块启用态）."""

from __future__ import annotations

from typing import Any

BUILTIN_SOURCE_NAME = "内置官方包"

__all__ = ["BUILTIN_SOURCE_NAME", "builtin_items"]


def builtin_items(*, ratings: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """官方内置包只读目录投影（过滤官方 ``kind``，含模块启停状态；只读不可安装 / 删除）。"""

    from common.core.modules.registry import enabled_module_ids
    from common.core.package import discover_package_records

    try:
        enabled_modules = enabled_module_ids()
        records = list(discover_package_records())
    except Exception:  # noqa: BLE001 包发现失败时不阻断运行时目录
        return []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in records:
        manifest = record.manifest
        if manifest.kind != "official" or manifest.id in seen:
            continue
        seen.add(manifest.id)
        modules = [
            {
                "id": module.id,
                "name": module.name or module.id,
                "level": module.level,
                "enabled": module.id in enabled_modules,
            }
            for module in manifest.modules
        ]
        enabled = any(item["enabled"] for item in modules) if modules else True
        rating = (ratings or {}).get(manifest.id, {})
        items.append(
            {
                "id": manifest.id,
                "name": manifest.name,
                "summary": manifest.description[:2000],
                "description": manifest.description,
                "latest_version": manifest.version,
                "version": manifest.version,
                "author": ", ".join(manifest.authors) or "xadmin",
                "license": manifest.license,
                "homepage": manifest.homepage,
                "repository": manifest.repository,
                "icon": manifest.icon,
                "categories": [],
                "tags": list(manifest.tags),
                "source_id": "",
                "source_name": BUILTIN_SOURCE_NAME,
                "source_type": "builtin",
                "origin": "builtin",
                "installed_version": manifest.version,
                "enabled": enabled,
                "updatable": False,
                "rating_avg": float(rating.get("average") or 0.0),
                "rating_count": int(rating.get("count") or 0),
                "updated_at": "",
                "modules": modules,
                "requires": list(manifest.requires),
                "host": manifest.host,
            }
        )
    return items
