#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场目录聚合：源刷新、多源检索 / 筛选 / 排序 / 分页、安装态与内置包投影.

- 刷新失败保留旧条目快照，只更新源 ``last_error``（不抛 500）；官方源 URL 为空时同样只记错误；
- 目录条目按 ``package_id`` 聚合多源（主条目按源 ``priority`` / id 选定），并叠加安装态
  （``devtools.contracts.plugin_runtime_admin`` 的安装记录 + 运行时插件列表）与评分；
- 官方内置包由 ``discover_package_records()`` 现场投影（只读，安装态视为已装且不可更新）；
- 版本兼容按 ``host`` / ``sdk.backend`` 约束对当前宿主版本与后端 SDK 版本判断。
"""

from __future__ import annotations

from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from .catalog_builtin import builtin_items
from .errors import CODE_INDEX_INVALID, PluginMarketError
from .source_serialize import serialize_source
from .sources import list_sources

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

__all__ = [
    "builtin_items",
    "clamp_page",
    "clamp_page_size",
    "current_host_version",
    "current_sdk_version",
    "installed_state_map",
    "list_catalog",
    "pick_compatible_version",
    "rating_map",
    "runtime_contract",
    "version_compatible",
]


def runtime_contract() -> Any:
    """惰性取契约门面（避免模块导入期加载宿主服务）。"""

    from devtools.contracts import plugin_runtime_admin

    return plugin_runtime_admin


def current_host_version() -> str:
    """当前宿主版本（``common.core.package.host_version``，事实源 ``server.const.VERSION``）。"""

    try:
        from common.core.package import host_version

        return str(host_version() or "").strip()
    except Exception:  # noqa: BLE001 未配置 Django 时按空版本处理（仅跳过版本约束校验）
        return ""


def current_sdk_version() -> str:
    """当前后端插件 SDK 版本（``common.plugin_sdk.PLUGIN_SDK_VERSION``）。"""

    try:
        from common.plugin_sdk import PLUGIN_SDK_VERSION

        return str(PLUGIN_SDK_VERSION or "").strip()
    except Exception:  # noqa: BLE001 SDK 常量不可用时跳过 SDK 约束校验
        return ""


def _specifier_contains(spec: Any, current: str) -> bool:
    text = str(spec or "").strip()
    if not text or not current:
        return True
    try:
        return bool(SpecifierSet(text).contains(Version(current), prereleases=True))
    except (InvalidSpecifier, InvalidVersion):
        return False


def version_compatible(version_entry: Any) -> bool:
    """版本条目是否与当前宿主 / 后端 SDK 兼容（``host`` / ``sdk.backend`` 约束）。"""

    if not isinstance(version_entry, dict):
        return False
    host_ok = _specifier_contains(version_entry.get("host"), current_host_version())
    sdk = version_entry.get("sdk")
    backend = str(sdk.get("backend") or "") if isinstance(sdk, dict) else ""
    return bool(host_ok and _specifier_contains(backend, current_sdk_version()))


def _version_key(raw: Any) -> Version:
    try:
        return Version(str(raw or ""))
    except InvalidVersion:
        return Version("0")


def _installable(version_entry: Any) -> bool:
    return isinstance(version_entry, dict) and bool(str(version_entry.get("sha256") or "").strip())


def pick_compatible_version(versions: Any, requested: Any = None) -> dict[str, Any] | None:
    """从版本列表选出可安装的兼容版本：指定版本精确命中，缺省取最高兼容版本。"""

    items = [item for item in (versions or []) if isinstance(item, dict)]
    if requested not in (None, ""):
        target = str(requested)
        for item in items:
            if str(item.get("version")) == target:
                return item if _installable(item) and version_compatible(item) else None
        return None
    candidates = [item for item in items if _installable(item) and version_compatible(item)]
    if not candidates:
        return None
    candidates.sort(key=lambda item: _version_key(item.get("version")), reverse=True)
    return candidates[0]


def installed_state_map() -> dict[str, dict[str, Any]]:
    """已安装运行时插件状态（安装记录 + 运行时插件列表合并；契约不可用时为空）。"""

    try:
        contract = runtime_contract()
        installations = contract.list_installed_packages()
        plugins = contract.list_runtime_plugins()
    except Exception:  # noqa: BLE001 契约不可用时目录仍可只读浏览
        return {}
    state: dict[str, dict[str, Any]] = {}
    for row in installations or []:
        if not isinstance(row, dict):
            continue
        package_id = str(row.get("package_id") or "").strip()
        if not package_id:
            continue
        mode = str(row.get("mode") or "runtime")
        state[package_id] = {
            "installed_version": str(row.get("version") or ""),
            "enabled": bool(row.get("enabled")),
            "mode": mode,
            "runtime": mode == "runtime",
        }
    for plugin in plugins or []:
        if not isinstance(plugin, dict):
            continue
        package_id = str(plugin.get("id") or "").strip()
        if not package_id:
            continue
        previous = state.get(package_id, {})
        state[package_id] = {
            "installed_version": str(plugin.get("version") or previous.get("installed_version") or ""),
            "enabled": bool(plugin.get("enabled")),
            "mode": "runtime",
            "runtime": True,
        }
    return state


def rating_map() -> dict[str, dict[str, Any]]:
    """各插件已发布评价汇总（``package_id -> {average, count}``）。"""

    from django.db.models import Avg, Count

    from plugin_market.models import PluginMarketReview

    rows = (
        PluginMarketReview.objects.filter(status=PluginMarketReview.Status.PUBLISHED)
        .values("package_id")
        .annotate(total=Count("id"), average=Avg("rating"))
    )
    return {
        str(row["package_id"]): {
            "average": round(float(row["average"] or 0.0), 2),
            "count": int(row["total"] or 0),
        }
        for row in rows
    }


def clamp_page(raw: Any, default: int = 1) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= 1 else default


def clamp_page_size(raw: Any, default: int = DEFAULT_PAGE_SIZE) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value < 1:
        return default
    return min(value, MAX_PAGE_SIZE)


def _entry_item(
    entry: Any,
    installed: dict[str, Any] | None,
    rating: dict[str, Any] | None,
    *,
    other_sources: list[Any] | None = None,
) -> dict[str, Any]:
    installed_version = str((installed or {}).get("installed_version") or "")
    best = pick_compatible_version(entry.versions)
    updatable = bool(installed_version and best and _version_key(best.get("version")) > _version_key(installed_version))
    return {
        "id": entry.package_id,
        "name": entry.name,
        "summary": entry.summary,
        "latest_version": entry.latest_version,
        "author": entry.author,
        "license": entry.license,
        "homepage": entry.homepage,
        "repository": entry.repository,
        "icon": entry.icon,
        "categories": list(entry.categories or []),
        "tags": list(entry.tags or []),
        "source_id": entry.source_id,
        "source_name": entry.source.name,
        "source_type": entry.source.source_type,
        "origin": "runtime",
        "installed_version": installed_version,
        "enabled": bool((installed or {}).get("enabled")),
        "updatable": updatable,
        "rating_avg": float((rating or {}).get("average") or 0.0),
        "rating_count": int((rating or {}).get("count") or 0),
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else "",
        "other_source_count": len(other_sources or []),
    }


def _parse_source_id(raw: Any) -> int | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, bool):
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _runtime_items(
    state: dict[str, dict[str, Any]],
    ratings: dict[str, dict[str, Any]],
    *,
    source_id: Any = None,
) -> list[dict[str, Any]]:
    from plugin_market.models import PluginMarketEntry

    queryset = PluginMarketEntry.objects.filter(source__enabled=True).select_related("source").order_by("id")
    if source_id not in (None, ""):
        parsed = _parse_source_id(source_id)
        if parsed is None:
            return []
        queryset = queryset.filter(source_id=parsed)
    grouped: dict[str, list[Any]] = {}
    for entry in queryset:
        grouped.setdefault(entry.package_id, []).append(entry)
    items: list[dict[str, Any]] = []
    for package_id, entries in grouped.items():
        entries.sort(key=lambda entry: (int(entry.source.priority), entry.source_id))
        primary = entries[0]
        items.append(_entry_item(primary, state.get(package_id), ratings.get(package_id), other_sources=entries[1:]))
    return items


def _has_category(item: dict[str, Any], category: str) -> bool:
    needle = str(category or "").strip().lower()
    return any(str(value).lower() == needle for value in (item.get("categories") or []))


def _matches_query(item: dict[str, Any], query: str) -> bool:
    needle = str(query or "").strip().lower()
    if not needle:
        return True
    haystack = [str(item.get("id") or ""), str(item.get("name") or ""), str(item.get("summary") or "")]
    haystack.extend(str(tag) for tag in (item.get("tags") or []))
    return any(needle in text.lower() for text in haystack)


def _matches_filters(
    item: dict[str, Any],
    *,
    query: str,
    category: str,
    installed: bool | None,
    updatable: bool | None,
) -> bool:
    if not _matches_query(item, query):
        return False
    if category and not _has_category(item, category):
        return False
    if installed is not None and bool(item.get("installed_version")) != bool(installed):
        return False
    if updatable is not None and bool(item.get("updatable")) != bool(updatable):
        return False
    return True


def _relevance_score(item: dict[str, Any], query: str) -> int:
    needle = query.lower()
    name = str(item.get("name") or "").lower()
    package_id = str(item.get("id") or "").lower()
    if needle in (name, package_id):
        return 0
    if name.startswith(needle):
        return 1
    if needle in name:
        return 2
    if needle in package_id:
        return 3
    if any(needle in str(tag).lower() for tag in (item.get("tags") or [])):
        return 4
    return 5


def _name_key(item: dict[str, Any]) -> str:
    return str(item.get("name") or "").lower()


def _sort_items(items: list[dict[str, Any]], *, sort: str, query: str) -> list[dict[str, Any]]:
    sort_value = str(sort or "relevance").strip().lower()
    if sort_value == "name":
        return sorted(items, key=lambda item: (_name_key(item), str(item.get("id") or "")))
    if sort_value == "updated":
        return sorted(
            items,
            key=lambda item: (str(item.get("updated_at") or ""), _name_key(item)),
            reverse=True,
        )
    if sort_value == "rating":
        return sorted(
            items,
            key=lambda item: (
                -float(item.get("rating_avg") or 0.0),
                -int(item.get("rating_count") or 0),
                _name_key(item),
            ),
        )
    if query:
        return sorted(
            items,
            key=lambda item: (_relevance_score(item, query), _name_key(item), str(item.get("id") or "")),
        )
    return sorted(items, key=lambda item: (_name_key(item), str(item.get("id") or "")))


def list_catalog(
    *,
    q: str = "",
    source_id: Any = None,
    category: str = "",
    origin: str = "all",
    installed: bool | None = None,
    updatable: bool | None = None,
    sort: str = "relevance",
    page: Any = 1,
    page_size: Any = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """聚合目录查询：检索 / 筛选 / 排序 / 分页，并返回源状态列表。"""

    origin_value = str(origin or "all").strip().lower()
    if origin_value not in {"all", "runtime", "builtin"}:
        raise PluginMarketError(CODE_INDEX_INVALID, f"origin 参数非法：{origin}")
    state = installed_state_map()
    ratings = rating_map()
    candidates: list[dict[str, Any]] = []
    runtime_ids: set[str] = set()
    if origin_value in {"all", "runtime"}:
        runtime_items = _runtime_items(state, ratings, source_id=source_id)
        runtime_ids = {item["id"] for item in runtime_items}
        candidates.extend(runtime_items)
    if origin_value in {"all", "builtin"} and source_id in (None, ""):
        for item in builtin_items(ratings=ratings):
            if item["id"] in runtime_ids:
                continue
            candidates.append(item)
    filtered = [
        item
        for item in candidates
        if _matches_filters(
            item,
            query=str(q or "").strip(),
            category=str(category or "").strip(),
            installed=installed,
            updatable=updatable,
        )
    ]
    ordered = _sort_items(filtered, sort=sort, query=str(q or "").strip())
    page_number = clamp_page(page)
    size = clamp_page_size(page_size)
    offset = (page_number - 1) * size
    sources = [serialize_source(source) for source in list_sources()]
    return {
        "items": ordered[offset : offset + size],
        "total": len(ordered),
        "page": page_number,
        "page_size": size,
        "sources": sources,
        "refreshing": False,
    }
