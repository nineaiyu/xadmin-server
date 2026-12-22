#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件源配置校验、CRUD 辅助、官方源保护与 Token 引用解析.

- 官方源（``is_system=True``）由 :func:`ensure_official_source` 保证存在，索引 URL 优先级为
  环境变量 → 同名 Django settings ``XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL`` →
  :data:`DEFAULT_OFFICIAL_INDEX_URL`（托管于文档站静态文件的官方索引，含官方示例 runtime
  插件）；官方源不可删除、不可改 URL / 类型 / 配置；
- Token 不入库明文：源配置只存引用键 ``token_setting_key``（读取同名 env / settings），
  GitHub 源另支持服务端 ``XADMIN_PLUGIN_MARKET_GITHUB_TOKEN`` 兜底；API 输出只给掩码态；
- 校验失败 / 重名 / 官方源保护冲突统一抛 ``XADM-PKG-445``，源不存在抛 ``XADM-PKG-442``。
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from django.db import IntegrityError
from django.utils import timezone

from common.utils import get_logger

from .errors import CODE_NOT_FOUND, CODE_SOURCE_CONFIG, PluginMarketError

logger = get_logger(__name__)

SOURCE_TYPE_INDEX = "index"
SOURCE_TYPE_GITHUB = "github"
SOURCE_TYPES = frozenset({SOURCE_TYPE_INDEX, SOURCE_TYPE_GITHUB})

OFFICIAL_SOURCE_NAME = "官方插件源"
OFFICIAL_INDEX_URL_ENV = "XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL"
DEFAULT_OFFICIAL_INDEX_URL = "https://docs.dvcloud.xin/plugins/xadmin-plugin-index.json"
GITHUB_TOKEN_ENV = "XADMIN_PLUGIN_MARKET_GITHUB_TOKEN"
DEFAULT_ASSET_PATTERN = "*.xadminpkg"
DEFAULT_MAX_RELEASES = 20
MAX_RELEASES = 50
DEFAULT_PRIORITY = 100
DEFAULT_STALE_SECONDS = 21600
STALE_SECONDS_ENV = "XADMIN_PLUGIN_MARKET_REFRESH_SECONDS"

TOKEN_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,127}$")
HOST_PATTERN = re.compile(
    r"^(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$"
)
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PACKAGE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
SENSITIVE_CONFIG_KEYS = frozenset({"token", "api_token", "access_token", "authorization", "password", "secret"})
INDEX_CONFIG_KEYS = frozenset({"allowed_hosts", "token_setting_key"})
GITHUB_CONFIG_KEYS = frozenset(
    {"repo", "asset_pattern", "include_prereleases", "max_releases", "pinned_sha256", "token_setting_key", "package_id"}
)

__all__ = [
    "DEFAULT_OFFICIAL_INDEX_URL",
    "OFFICIAL_SOURCE_NAME",
    "SOURCE_TYPE_GITHUB",
    "SOURCE_TYPE_INDEX",
    "create_source",
    "delete_source",
    "ensure_official_source",
    "get_source",
    "list_sources",
    "normalize_config",
    "official_index_url",
    "resolve_token",
    "source_stale",
    "token_configured",
    "update_source",
]


def _config_error(message: str) -> PluginMarketError:
    return PluginMarketError(CODE_SOURCE_CONFIG, message)


def _not_found(message: str) -> PluginMarketError:
    return PluginMarketError(CODE_NOT_FOUND, message)


def _settings_value(name: str) -> str:
    try:
        from django.conf import settings

        return str(getattr(settings, name, "") or "").strip()
    except Exception:  # noqa: BLE001 Django 未配置时按空值处理
        return ""


def official_index_url() -> str:
    """官方源索引 URL：环境变量优先，其次同名 Django settings，默认文档站官方索引。"""

    return (
        os.environ.get(OFFICIAL_INDEX_URL_ENV, "").strip()
        or _settings_value(OFFICIAL_INDEX_URL_ENV)
        or DEFAULT_OFFICIAL_INDEX_URL
    )


def stale_seconds() -> int:
    raw = os.environ.get(STALE_SECONDS_ENV, "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return DEFAULT_STALE_SECONDS


def source_stale(source: Any) -> bool:
    """源是否过期（从未刷新或超过刷新间隔未刷新）。"""

    last = getattr(source, "last_refreshed_at", None)
    if not isinstance(last, datetime):
        return True
    return bool((timezone.now() - last) > timedelta(seconds=stale_seconds()))


def _as_bool(value: Any, field: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    raise _config_error(f"{field} 必须是布尔值")


def _optional_positive_int(value: Any, field: str, *, default: int, maximum: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise _config_error(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise _config_error(f"{field} 必须是整数") from exc
    if number < 0 or number > maximum:
        raise _config_error(f"{field} 超出允许范围 0~{maximum}")
    return number


def _allowed_hosts(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _config_error("allowed_hosts 必须是主机名字符串数组")
    if len(value) > 50:
        raise _config_error("allowed_hosts 数量超过上限 50")
    hosts: list[str] = []
    for raw in value:
        host = str(raw or "").strip().lower().rstrip(".")
        if not host or not HOST_PATTERN.match(host):
            raise _config_error(f"allowed_hosts 含非法主机名：{raw!r}")
        if host not in hosts:
            hosts.append(host)
    return hosts


def _token_setting_key(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not TOKEN_KEY_PATTERN.match(text):
        raise _config_error("token_setting_key 必须是形如 XADMIN_PLUGIN_MARKET_TOKEN 的引用键名")
    return text


def _pinned_sha256(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _config_error("pinned_sha256 必须是版本到 sha256 的映射对象")
    result: dict[str, str] = {}
    for version, digest in value.items():
        key = str(version or "").strip()
        text = str(digest or "").strip()
        if not key or not SHA256_PATTERN.match(text):
            raise _config_error(f"pinned_sha256[{key!r}] 必须是 64 位十六进制摘要")
        result[key] = text.lower()
    return result


def _reject_sensitive_keys(config: dict[str, Any]) -> None:
    for key in config:
        if str(key).strip().lower() in SENSITIVE_CONFIG_KEYS:
            raise _config_error(f"禁止在源配置中保存明文 Token（{key}），请使用 token_setting_key 引用")


def normalize_config(source_type: str, config: Any) -> dict[str, Any]:
    """按源类型校验并归一化 ``config``（拒绝明文 Token 字段与未知字段）。"""

    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise _config_error("config 必须是 JSON 对象")
    _reject_sensitive_keys(config)
    if source_type == SOURCE_TYPE_INDEX:
        unknown = sorted(set(config) - INDEX_CONFIG_KEYS)
        if unknown:
            raise _config_error(f"index 源配置包含未知字段：{'、'.join(unknown)}")
        result: dict[str, Any] = {"allowed_hosts": _allowed_hosts(config.get("allowed_hosts"))}
        token_key = _token_setting_key(config.get("token_setting_key"))
        if token_key:
            result["token_setting_key"] = token_key
        return result
    if source_type == SOURCE_TYPE_GITHUB:
        unknown = sorted(set(config) - GITHUB_CONFIG_KEYS)
        if unknown:
            raise _config_error(f"github 源配置包含未知字段：{'、'.join(unknown)}")
        repo = str(config.get("repo") or "").strip()
        if not REPO_PATTERN.match(repo):
            raise _config_error("github 源缺少合法 repo（形如 owner/name）")
        asset_pattern = str(config.get("asset_pattern") or DEFAULT_ASSET_PATTERN).strip()
        if not asset_pattern or len(asset_pattern) > 128:
            raise _config_error("asset_pattern 长度非法")
        max_releases = _optional_positive_int(
            config.get("max_releases"), "max_releases", default=DEFAULT_MAX_RELEASES, maximum=MAX_RELEASES
        )
        if max_releases < 1:
            raise _config_error("max_releases 至少为 1")
        result = {
            "repo": repo,
            "asset_pattern": asset_pattern,
            "include_prereleases": _as_bool(config.get("include_prereleases"), "include_prereleases"),
            "max_releases": max_releases,
            "pinned_sha256": _pinned_sha256(config.get("pinned_sha256")),
        }
        token_key = _token_setting_key(config.get("token_setting_key"))
        if token_key:
            result["token_setting_key"] = token_key
        package_id = str(config.get("package_id") or "").strip()
        if package_id:
            if not PACKAGE_ID_PATTERN.match(package_id) or len(package_id) > 128:
                raise _config_error(f"package_id 不合法：{package_id!r}")
            result["package_id"] = package_id
        return result
    raise _config_error(f"不支持的源类型：{source_type!r}")


def _validate_index_url(url: Any, *, required: bool) -> str:
    text = str(url or "").strip()
    if not text:
        if required:
            raise _config_error("index 源缺少索引 URL")
        return ""
    if len(text) > 512:
        raise _config_error("索引 URL 超过长度上限 512")
    if any(ch.isspace() for ch in text):
        raise _config_error("索引 URL 含空白字符")
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"}:
        raise _config_error("索引 URL 仅支持 http/https 协议")
    if not parts.hostname:
        raise _config_error("索引 URL 缺少主机名")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise _config_error("索引 URL 不允许携带 userinfo")
    try:
        _port = parts.port
    except ValueError as exc:
        raise _config_error(f"索引 URL 端口非法：{exc}") from exc
    return text


def _validate_and_normalize(
    source_type: str,
    url: Any,
    config: Any,
    *,
    require_url: bool,
) -> tuple[str, dict[str, Any]]:
    if source_type not in SOURCE_TYPES:
        raise _config_error(f"不支持的源类型：{source_type!r}")
    if source_type == SOURCE_TYPE_GITHUB:
        if str(url or "").strip():
            raise _config_error("github 源不需要 url，请填写 config.repo")
        normalized_url = ""
    else:
        normalized_url = _validate_index_url(url, required=require_url)
    return normalized_url, normalize_config(source_type, config)


def get_source(pk: Any) -> Any:
    """按主键读取插件源（不存在抛 ``XADM-PKG-442``）。"""

    from plugin_market.models import PluginMarketSource

    source = PluginMarketSource.objects.filter(pk=pk).first() if pk not in (None, "") else None
    if source is None:
        raise _not_found(f"插件源不存在：{pk}")
    return source


def _resolve_obj(source_or_pk: Any) -> Any:
    if hasattr(source_or_pk, "pk") and hasattr(source_or_pk, "source_type"):
        return source_or_pk
    return get_source(source_or_pk)


def _ensure_unique_name(name: str, *, exclude_pk: Any = None) -> None:
    from plugin_market.models import PluginMarketSource

    queryset = PluginMarketSource.objects.filter(name=name)
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    if queryset.exists():
        raise _config_error(f"插件源名称已存在：{name}")


def ensure_official_source() -> Any:
    """保证官方源存在（不可删、不可改 URL / 类型；URL 随配置同步）。"""

    from plugin_market.models import PluginMarketSource

    url = official_index_url()
    source, created = PluginMarketSource.objects.get_or_create(
        name=OFFICIAL_SOURCE_NAME,
        defaults={
            "source_type": SOURCE_TYPE_INDEX,
            "url": url,
            "config": {"allowed_hosts": []},
            "enabled": True,
            "allow_private_network": False,
            "is_system": True,
            "priority": 0,
        },
    )
    if created:
        return source
    changed: list[str] = []
    if not source.is_system:
        source.is_system = True
        changed.append("is_system")
    if source.source_type != SOURCE_TYPE_INDEX:
        source.source_type = SOURCE_TYPE_INDEX
        changed.append("source_type")
    if source.url != url:
        source.url = url
        changed.append("url")
        # URL 漂移后旧地址的失败信息与条件请求缓存已失效：清零避免页面展示过时的源错误
        # 或拿旧 ETag 对新索引误判 304；条目快照保留到下次刷新成功替换。
        if source.last_error:
            source.last_error = ""
            changed.append("last_error")
        if source.etag or source.last_modified:
            source.etag = ""
            source.last_modified = ""
            changed.extend(["etag", "last_modified"])
    if changed:
        source.save(update_fields=[*changed, "updated_at"])
    return source


def list_sources() -> list[Any]:
    """列出全部插件源（含官方源，按 priority / id 排序）。"""

    from plugin_market.models import PluginMarketSource

    ensure_official_source()
    return list(PluginMarketSource.objects.all().order_by("priority", "id"))


def create_source(data: Any) -> Any:
    """创建自定义源（校验类型 / URL / 配置 / 名称唯一；不接受 is_system）。"""

    from plugin_market.models import PluginMarketSource

    if not isinstance(data, dict):
        raise _config_error("请求体必须是 JSON 对象")
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 128:
        raise _config_error("源名称不能为空且长度不超过 128")
    source_type = str(data.get("source_type") or SOURCE_TYPE_INDEX).strip().lower()
    require_url = source_type == SOURCE_TYPE_INDEX
    url, config = _validate_and_normalize(source_type, data.get("url"), data.get("config"), require_url=require_url)
    _ensure_unique_name(name)
    try:
        return PluginMarketSource.objects.create(
            name=name,
            source_type=source_type,
            url=url,
            config=config,
            enabled=_as_bool(data.get("enabled"), "enabled", default=True),
            allow_private_network=_as_bool(data.get("allow_private_network"), "allow_private_network"),
            is_system=False,
            priority=_optional_positive_int(data.get("priority"), "priority", default=DEFAULT_PRIORITY, maximum=100000),
        )
    except IntegrityError as exc:
        raise _config_error(f"插件源名称已存在：{name}") from exc


def _apply_official_patch(source: Any, data: dict[str, Any]) -> Any:
    changed: list[str] = []
    if "enabled" in data:
        enabled = _as_bool(data.get("enabled"), "enabled", default=bool(source.enabled))
        if enabled != bool(source.enabled):
            source.enabled = enabled
            changed.append("enabled")
    for key in ("name", "source_type", "url", "config", "allow_private_network", "priority"):
        if key not in data:
            continue
        current = getattr(source, key)
        incoming = data.get(key)
        if key == "config":
            same = incoming is None or normalize_config(SOURCE_TYPE_INDEX, incoming) == current
        elif key == "allow_private_network":
            same = _as_bool(incoming, "allow_private_network") == bool(current)
        elif key == "priority":
            same = str(incoming) == str(current)
        else:
            same = str(incoming or "") == str(current or "")
        if not same:
            raise _config_error("官方源仅可修改启用状态，不可修改名称 / 类型 / URL / 配置")
    if changed:
        source.save(update_fields=[*changed, "updated_at"])
    return source


def update_source(source_or_pk: Any, data: Any) -> Any:
    """修改插件源（官方源仅可改 ``enabled``；自定义源校验合并后的 URL / 类型 / 配置）。"""

    source = _resolve_obj(source_or_pk)
    if not isinstance(data, dict):
        raise _config_error("请求体必须是 JSON 对象")
    if source.is_system:
        return _apply_official_patch(source, data)
    if "name" in data:
        name = str(data.get("name") or "").strip()
        if not name or len(name) > 128:
            raise _config_error("源名称不能为空且长度不超过 128")
        _ensure_unique_name(name, exclude_pk=source.pk)
        source.name = name
    source_type = str(data.get("source_type") or source.source_type).strip().lower()
    url_input = data.get("url") if "url" in data else source.url
    config_input = data.get("config") if "config" in data else source.config
    url, config = _validate_and_normalize(
        source_type, url_input, config_input, require_url=source_type == SOURCE_TYPE_INDEX
    )
    source.source_type = source_type
    source.url = url
    source.config = config
    if "enabled" in data:
        source.enabled = _as_bool(data.get("enabled"), "enabled", default=bool(source.enabled))
    if "allow_private_network" in data:
        source.allow_private_network = _as_bool(data.get("allow_private_network"), "allow_private_network")
    if "priority" in data:
        source.priority = _optional_positive_int(
            data.get("priority"), "priority", default=source.priority, maximum=100000
        )
    try:
        source.save()
    except IntegrityError as exc:
        raise _config_error(f"插件源名称已存在：{source.name}") from exc
    return source


def delete_source(source_or_pk: Any) -> None:
    """删除自定义源（官方源不可删除；级联删除条目，评价保留）。"""

    source = _resolve_obj(source_or_pk)
    if source.is_system:
        raise _config_error("官方源不可删除")
    source.delete()


def _read_token_reference(key: str) -> str:
    value = os.environ.get(key, "").strip()
    if value:
        return value
    return _settings_value(key)


def resolve_token(source: Any) -> str:
    """解析源 Token：引用键 env / settings 优先，GitHub 源回退服务端环境变量。"""

    config = getattr(source, "config", None)
    config_map = config if isinstance(config, dict) else {}
    key = str(config_map.get("token_setting_key") or "").strip()
    if key and TOKEN_KEY_PATTERN.match(key):
        token = _read_token_reference(key)
        if token:
            return token
    if str(getattr(source, "source_type", "")) == SOURCE_TYPE_GITHUB:
        return os.environ.get(GITHUB_TOKEN_ENV, "").strip()
    return ""


def token_configured(source: Any) -> bool:
    """源是否已配置 Token（只返回布尔态，不暴露明文；序列化见 ``source_serialize``）."""

    return bool(resolve_token(source))
