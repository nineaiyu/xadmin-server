#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件源刷新 / 测试连接 / 批量刷新（索引源与 GitHub Releases 源统一入口）.

刷新失败保留旧条目快照，只更新源 ``last_error``（不抛 500）；成功时在事务内替换该源
全部条目并更新 ``last_refreshed_at`` / ``etag`` / ``last_modified``；支持 304 未变更短路。
"""

from __future__ import annotations

from typing import Any

from .errors import CODE_INDEX_INVALID, CODE_NOT_FOUND, CODE_SOURCE_UNREACHABLE, PluginMarketError
from .fetcher import Fetcher, allowed_hosts_for_source, index_max_bytes
from .github import fetch_releases
from .index_protocol import parse_index
from .source_serialize import serialize_source
from .sources import SOURCE_TYPE_GITHUB

__all__ = ["refresh_all_sources", "refresh_source", "test_source"]


def _latest_of(plugin: dict[str, Any]) -> str:
    for item in plugin.get("versions") or []:
        if isinstance(item, dict) and item.get("version"):
            return str(item["version"])
    return ""


def _entry_from_plugin(source: Any, plugin: dict[str, Any]) -> Any:
    from plugin_market.models import PluginMarketEntry

    package_id = str(plugin.get("id") or "").strip()[:128]
    return PluginMarketEntry(
        source=source,
        package_id=package_id,
        name=str(plugin.get("name") or package_id)[:200],
        summary=str(plugin.get("summary") or ""),
        latest_version=(str(plugin.get("latest") or "") or _latest_of(plugin))[:64],
        categories=list(plugin.get("categories") or []),
        tags=list(plugin.get("tags") or []),
        author=str(plugin.get("author") or "")[:128],
        license=str(plugin.get("license") or "")[:64],
        icon=str(plugin.get("icon") or "")[:512],
        homepage=str(plugin.get("homepage") or "")[:512],
        repository=str(plugin.get("repository") or "")[:512],
        versions=list(plugin.get("versions") or []),
        metadata={"description": str(plugin.get("description") or "")},
    )


def _fetch_source_plugins(source: Any, fetcher: Any = None) -> dict[str, Any]:
    """按源类型拉取并解析目录条目（不落库）；失败抛 :class:`PluginMarketError`。"""

    if source.source_type == SOURCE_TYPE_GITHUB:
        data = fetch_releases(source, fetcher=fetcher)
        return {
            "plugins": data["plugins"],
            "problems": data["problems"],
            "etag": "",
            "last_modified": "",
            "not_modified": False,
        }
    url = str(source.url or "").strip()
    if not url:
        raise PluginMarketError(
            CODE_SOURCE_UNREACHABLE, "插件源未配置索引地址（官方源请配置 XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL）"
        )
    client = fetcher or Fetcher()
    payload, result = client.get_json(
        url,
        allow_private_network=bool(source.allow_private_network),
        allowed_hosts=allowed_hosts_for_source(source),
        headers={"Accept": "application/json"},
        max_bytes=index_max_bytes(),
        etag=str(getattr(source, "etag", "") or ""),
        last_modified=str(getattr(source, "last_modified", "") or ""),
        parse_error_code=CODE_INDEX_INVALID,
    )
    if payload is None:
        return {
            "plugins": None,
            "problems": [],
            "etag": str(getattr(source, "etag", "") or ""),
            "last_modified": str(getattr(source, "last_modified", "") or ""),
            "not_modified": True,
        }
    parsed = parse_index(payload, index_url=url)
    return {
        "plugins": parsed["plugins"],
        "problems": [],
        "etag": str(result.etag or "")[:256],
        "last_modified": str(result.last_modified or "")[:256],
        "not_modified": False,
    }


def _record_refresh_error(source: Any, message: str) -> None:
    from django.utils import timezone

    from plugin_market.models import PluginMarketSource

    text = str(message or "")[:2000]
    try:
        PluginMarketSource.objects.filter(pk=source.pk).update(last_error=text, updated_at=timezone.now())
    except Exception:  # noqa: BLE001 状态写入失败仅告警
        pass
    source.last_error = text


def _refresh_failure(source: Any, message: str, problem: dict[str, Any]) -> dict[str, Any]:
    _record_refresh_error(source, message)
    return {"ok": False, "error": message, "problems": [problem], "source": serialize_source(source)}


def refresh_source(source: Any, *, fetcher: Any = None) -> dict[str, Any]:
    """刷新单个源：成功事务内替换该源条目并更新刷新缓存；失败保留旧条目只写 ``last_error``."""

    from django.db import transaction
    from django.utils import timezone

    from plugin_market.models import PluginMarketEntry, PluginMarketSource

    try:
        fetched = _fetch_source_plugins(source, fetcher)
    except PluginMarketError as exc:
        return _refresh_failure(source, exc.message, exc.to_problem())
    except Exception as exc:  # noqa: BLE001 刷新异常转结构化失败，不抛 500
        message = f"刷新插件源失败：{exc}"
        return _refresh_failure(source, message, {"code": CODE_SOURCE_UNREACHABLE, "message": message})
    problems = [item for item in (fetched.get("problems") or []) if isinstance(item, dict)]
    now = timezone.now()
    with transaction.atomic():
        locked = PluginMarketSource.objects.select_for_update().filter(pk=source.pk).first()
        if locked is None:
            raise PluginMarketError(CODE_NOT_FOUND, f"插件源不存在：{source.pk}")
        if fetched.get("not_modified"):
            locked.last_refreshed_at = now
            locked.last_error = ""
            locked.save(update_fields=["last_refreshed_at", "last_error", "updated_at"])
            entries = PluginMarketEntry.objects.filter(source=locked).count()
            return {
                "ok": True,
                "source": serialize_source(locked),
                "entries": entries,
                "problems": problems,
                "not_modified": True,
            }
        plugins = [item for item in (fetched.get("plugins") or []) if isinstance(item, dict) and item.get("id")]
        PluginMarketEntry.objects.filter(source=locked).delete()
        PluginMarketEntry.objects.bulk_create([_entry_from_plugin(locked, plugin) for plugin in plugins])
        locked.last_refreshed_at = now
        locked.etag = str(fetched.get("etag") or "")[:256]
        locked.last_modified = str(fetched.get("last_modified") or "")[:256]
        locked.last_error = "; ".join(str(item.get("message") or "") for item in problems)[:2000]
        locked.save(update_fields=["last_refreshed_at", "etag", "last_modified", "last_error", "updated_at"])
        source = locked
    return {
        "ok": True,
        "source": serialize_source(source),
        "entries": len(plugins),
        "problems": problems,
        "not_modified": False,
    }


def test_source(source: Any, *, fetcher: Any = None) -> dict[str, Any]:
    """仅探测拉取与解析，不落库（表单「测试连接」）。"""

    try:
        fetched = _fetch_source_plugins(source, fetcher)
    except PluginMarketError as exc:
        return {"ok": False, "error": exc.message, "problems": [exc.to_problem()]}
    plugins = fetched.get("plugins")
    problems = [item for item in (fetched.get("problems") or []) if isinstance(item, dict)]
    return {
        "ok": True,
        "source_id": source.pk,
        "entries": len(plugins) if plugins is not None else 0,
        "not_modified": bool(fetched.get("not_modified")),
        "problems": problems,
    }


def refresh_all_sources(*, fetcher: Any = None) -> dict[str, Any]:
    """刷新全部启用源，返回统计（单源失败隔离，不向外抛异常）。"""

    from plugin_market.models import PluginMarketSource

    from .sources import ensure_official_source

    ensure_official_source()
    sources = list(PluginMarketSource.objects.filter(enabled=True).order_by("priority", "id"))
    stats: dict[str, Any] = {
        "ok": True,
        "total": len(sources),
        "refreshed": 0,
        "failed": 0,
        "errors": [],
    }
    for source in sources:
        try:
            result = refresh_source(source, fetcher=fetcher)
        except Exception as exc:  # noqa: BLE001 单源异常隔离
            stats["failed"] += 1
            stats["errors"].append({"source_id": source.pk, "error": f"{type(exc).__name__}: {exc}"})
            continue
        if result.get("ok"):
            stats["refreshed"] += 1
        else:
            stats["failed"] += 1
            stats["errors"].append({"source_id": source.pk, "error": str(result.get("error") or "")})
    stats["ok"] = stats["failed"] == 0
    return stats
