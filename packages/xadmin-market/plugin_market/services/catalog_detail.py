#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场详情与更新检测：多源聚合、版本兼容标注、安装态与评价汇总.

详情以 ``catalog`` 的目录条目与版本兼容 / 安装态辅助为基础，额外提供：
- 主条目 + 其他来源列表、全部版本（附 ``compatible`` / ``installable``）、授权态与评价；
- 官方内置包只读详情（模块启停状态）；
- 已安装运行时插件的可更新列表（当前宿主 / SDK 兼容的最高版本 > 已装版本）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .catalog import (
    _version_key,
    installed_state_map,
    pick_compatible_version,
    runtime_contract,
    version_compatible,
)
from .catalog_builtin import BUILTIN_SOURCE_NAME
from .errors import CODE_NOT_FOUND, PluginMarketError
from .reviews import recent_published_reviews, review_summary
from .source_serialize import serialize_source

__all__ = ["compute_updates", "get_plugin_detail"]


def _iso(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else ""


def _enrich_versions(versions: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in versions or []:
        if not isinstance(item, dict):
            continue
        enriched = dict(item)
        enriched["compatible"] = version_compatible(item)
        enriched["installable"] = bool(str(item.get("sha256") or "").strip())
        result.append(enriched)
    result.sort(key=lambda entry: _version_key(entry.get("version")), reverse=True)
    return result


def _granted_permissions(package_id: str) -> list[str]:
    try:
        rows = runtime_contract().list_package_grants(package_id)
    except Exception:  # noqa: BLE001 授权读取失败按空授权展示
        return []
    return [str(row.get("permission") or "") for row in rows or [] if isinstance(row, dict) and row.get("permission")]


def _int_or_none(raw: Any) -> int | None:
    if raw in (None, "") or isinstance(raw, bool):
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _entries_for(package_id: str, source_id: Any) -> list[Any]:
    from plugin_market.models import PluginMarketEntry

    queryset = PluginMarketEntry.objects.select_related("source").filter(package_id=package_id)
    if source_id not in (None, ""):
        parsed = _int_or_none(source_id)
        if parsed is None:
            return []
        queryset = queryset.filter(source_id=parsed)
    else:
        queryset = queryset.filter(source__enabled=True)
    return list(queryset.order_by("id"))


def _runtime_detail(package_id: str, entries: list[Any]) -> dict[str, Any]:
    entries.sort(key=lambda entry: (int(entry.source.priority), entry.source_id))
    primary = entries[0]
    state = installed_state_map().get(package_id, {})
    installed_version = str(state.get("installed_version") or "")
    versions = _enrich_versions(primary.versions)
    best = pick_compatible_version(primary.versions)
    updatable = bool(installed_version and best and _version_key(best.get("version")) > _version_key(installed_version))
    summary = review_summary(package_id)
    metadata = primary.metadata if isinstance(primary.metadata, dict) else {}
    source_list = [serialize_source(entry.source) for entry in entries]
    problems = [
        {
            "source_id": source.get("id"),
            "source_name": source.get("name"),
            "code": "XADM-PKG-440",
            "message": str(source.get("last_error") or ""),
        }
        for source in source_list
        if source.get("last_error")
    ]
    return {
        "id": primary.package_id,
        "name": primary.name,
        "summary": primary.summary,
        "description": str(metadata.get("description") or ""),
        "latest_version": primary.latest_version,
        "author": primary.author,
        "license": primary.license,
        "homepage": primary.homepage,
        "repository": primary.repository,
        "icon": primary.icon,
        "categories": list(primary.categories or []),
        "tags": list(primary.tags or []),
        "source_id": primary.source_id,
        "source_name": primary.source.name,
        "source_type": primary.source.source_type,
        "origin": "runtime",
        "installed_version": installed_version,
        "enabled": bool(state.get("enabled")),
        "updatable": updatable,
        "rating_avg": float(summary["average"]),
        "rating_count": int(summary["count"]),
        "updated_at": _iso(primary.updated_at),
        "versions": versions,
        "sources": source_list,
        "other_sources": [
            {
                "source_id": entry.source_id,
                "source_name": entry.source.name,
                "source_type": entry.source.source_type,
                "latest_version": entry.latest_version,
            }
            for entry in entries[1:]
        ],
        "granted_permissions": _granted_permissions(package_id),
        "rating": summary,
        "reviews": recent_published_reviews(package_id),
        "problems": problems,
        "requires": [],
        "modules": [],
        "host": "",
    }


def _builtin_detail(package_id: str) -> dict[str, Any] | None:
    try:
        from common.core.modules.registry import enabled_module_ids
        from common.core.package import discover_package_records

        enabled_modules = enabled_module_ids()
        records = list(discover_package_records())
    except Exception:  # noqa: BLE001 包发现失败按未找到处理
        return None
    manifest = None
    for record in records:
        if record.manifest.kind == "official" and record.manifest.id == package_id:
            manifest = record.manifest
            break
    if manifest is None:
        return None
    modules = [
        {
            "id": module.id,
            "name": module.name or module.id,
            "level": module.level,
            "enabled": module.id in enabled_modules,
        }
        for module in manifest.modules
    ]
    summary = review_summary(package_id)
    sdk = {"backend": manifest.sdk_backend, "frontend": manifest.sdk_frontend}
    versions = _enrich_versions(
        [
            {
                "version": manifest.version,
                "host": manifest.host,
                "sdk": sdk,
                "published_at": "",
                "size": 0,
                "sha256": "",
                "signature": None,
                "download_url": "",
                "permissions": list(manifest.permissions),
                "changelog": "",
                "deprecated": False,
            }
        ]
    )
    return {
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
        "enabled": any(item["enabled"] for item in modules) if modules else True,
        "updatable": False,
        "rating_avg": float(summary["average"]),
        "rating_count": int(summary["count"]),
        "updated_at": "",
        "versions": versions,
        "sources": [],
        "other_sources": [],
        "granted_permissions": [],
        "rating": summary,
        "reviews": recent_published_reviews(package_id),
        "problems": [],
        "requires": list(manifest.requires),
        "modules": modules,
        "host": manifest.host,
    }


def get_plugin_detail(package_id: str, source_id: Any = None) -> dict[str, Any]:
    """插件详情：多源聚合主条目 + 全部版本 + 安装态 / 授权 / 评价；未找到抛 ``XADM-PKG-442``."""

    text = str(package_id or "").strip()
    if not text:
        raise PluginMarketError(CODE_NOT_FOUND, "插件标识不能为空")
    entries = _entries_for(text, source_id)
    if entries:
        return _runtime_detail(text, entries)
    if source_id in (None, ""):
        detail = _builtin_detail(text)
        if detail is not None:
            return detail
    raise PluginMarketError(CODE_NOT_FOUND, f"未找到插件：{text}")


def _target_version(versions: Any, installed_version: str) -> dict[str, Any] | None:
    target: dict[str, Any] | None = None
    installed_key = _version_key(installed_version)
    for item in versions or []:
        if not isinstance(item, dict):
            continue
        if not str(item.get("sha256") or "").strip() or not version_compatible(item):
            continue
        if _version_key(item.get("version")) <= installed_key:
            continue
        if target is None or _version_key(item.get("version")) > _version_key(target.get("version")):
            target = item
    return target


def compute_updates() -> dict[str, Any]:
    """已安装运行时插件 × 目录最新兼容版本的可更新列表（不提示降级）。"""

    from plugin_market.models import PluginMarketEntry

    state = installed_state_map()
    entries = list(PluginMarketEntry.objects.filter(source__enabled=True).select_related("source").order_by("id"))
    if not entries:
        return {
            "items": [],
            "total": 0,
            "problems": [{"code": CODE_NOT_FOUND, "message": "插件目录为空，请先刷新插件源"}],
        }
    grouped: dict[str, list[Any]] = {}
    for entry in entries:
        grouped.setdefault(entry.package_id, []).append(entry)
    items: list[dict[str, Any]] = []
    for package_id, meta in sorted(state.items()):
        if not meta.get("runtime"):
            continue
        installed_version = str(meta.get("installed_version") or "")
        candidates = grouped.get(package_id) or []
        if not installed_version or not candidates:
            continue
        candidates.sort(key=lambda entry: (int(entry.source.priority), entry.source_id))
        primary = candidates[0]
        target = _target_version(primary.versions, installed_version)
        if target is None:
            continue
        items.append(
            {
                "package_id": package_id,
                "name": primary.name,
                "installed_version": installed_version,
                "latest_version": str(target.get("version") or ""),
                "changelog": str(target.get("changelog") or ""),
                "published_at": str(target.get("published_at") or ""),
                "size": int(target.get("size") or 0),
                "sha256": str(target.get("sha256") or ""),
                "permissions": list(target.get("permissions") or []),
                "host": str(target.get("host") or ""),
                "sdk": dict(target.get("sdk") or {}),
                "source_id": primary.source_id,
                "source_name": primary.source.name,
                "source_type": primary.source.source_type,
                "origin": "runtime",
                "enabled": bool(meta.get("enabled")),
            }
        )
    return {"items": items, "total": len(items), "problems": []}
