#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场索引协议解析与校验（``xadmin-plugin-index.json``，schemaVersion 1）.

索引视为不可信元数据：只做长度 / 数量 / 类型 / URL 格式上限校验，不执行任何内容；
超限或结构非法统一抛 ``XADM-PKG-441``。``downloadUrl`` 支持相对索引 URL 解析，
绝对 URL 仅允许 ``http(s)`` 且不含 userinfo（主机白名单在下载侧另行校验）。
"""

from __future__ import annotations

import re
from typing import Any, NoReturn
from urllib.parse import urljoin, urlsplit

from packaging.version import InvalidVersion, Version

from common.core.package.models import is_valid_declared_permission_name

from .errors import CODE_INDEX_INVALID, PluginMarketError

SCHEMA_VERSION = 1
MAX_PLUGINS = 500
MAX_VERSIONS = 50
MAX_LIST_ITEMS = 50
MAX_LIST_ITEM_LENGTH = 64
MAX_PACKAGE_ID_LENGTH = 128
MAX_NAME_LENGTH = 200
MAX_SUMMARY_LENGTH = 2000
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_CHANGELOG_BYTES = 8 * 1024
MAX_TEXT_LENGTH = 512
MAX_URL_LENGTH = 2048
MAX_SPECIFIER_LENGTH = 128

ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
HASH_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")

__all__ = [
    "IndexValidationError",
    "MAX_DESCRIPTION_BYTES",
    "MAX_PLUGINS",
    "MAX_VERSIONS",
    "SCHEMA_VERSION",
    "parse_index",
]


class IndexValidationError(PluginMarketError):
    """索引格式非法 / 字段越界 / 超出上限（``XADM-PKG-441``）。"""

    def __init__(self, message: str) -> None:
        super().__init__(CODE_INDEX_INVALID, message)


def _fail(message: str) -> NoReturn:
    raise IndexValidationError(message)


def _optional_str(data: dict[str, Any], key: str, context: str, *, max_length: int = MAX_TEXT_LENGTH) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        _fail(f"{context}.{key} 必须是字符串")
    text = value.strip()
    if len(text) > max_length:
        _fail(f"{context}.{key} 超过长度上限 {max_length}")
    return text


def _required_str(data: dict[str, Any], key: str, context: str, *, max_length: int) -> str:
    text = _optional_str(data, key, context, max_length=max_length)
    if not text:
        _fail(f"{context}.{key} 不能为空")
    return text


def _bounded_bytes(data: dict[str, Any], key: str, context: str, *, limit: int) -> str:
    text = _optional_str(data, key, context, max_length=limit)
    if len(text.encode("utf-8")) > limit:
        _fail(f"{context}.{key} 超过大小上限 {limit} 字节")
    return text


def _string_list(value: Any, field: str, context: str, *, max_items: int = MAX_LIST_ITEMS) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        _fail(f"{context}.{field} 必须是字符串数组")
    if len(value) > max_items:
        _fail(f"{context}.{field} 数量超过上限 {max_items}")
    items: list[str] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, str) or not raw.strip():
            _fail(f"{context}.{field}[{index}] 必须是非空字符串")
        text = raw.strip()
        if len(text) > MAX_LIST_ITEM_LENGTH:
            _fail(f"{context}.{field}[{index}] 超过长度上限 {MAX_LIST_ITEM_LENGTH}")
        if text not in items:
            items.append(text)
    return items


def _http_url(value: str, context: str) -> str:
    """校验绝对 ``http(s)`` URL（禁 userinfo / 空主机 / 超长）。"""

    if len(value) > MAX_URL_LENGTH:
        _fail(f"{context} 超过长度上限 {MAX_URL_LENGTH}")
    if any(ch.isspace() for ch in value):
        _fail(f"{context} 含空白字符")
    parts = urlsplit(value)
    if parts.scheme.lower() not in {"http", "https"}:
        _fail(f"{context} 仅支持 http/https 协议")
    if not parts.hostname:
        _fail(f"{context} 缺少主机名")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        _fail(f"{context} 不允许携带 userinfo")
    try:
        _port = parts.port
    except ValueError:
        _fail(f"{context} 端口非法")
    return value


def _optional_http_url(data: dict[str, Any], key: str, context: str) -> str:
    raw = _optional_str(data, key, context, max_length=MAX_URL_LENGTH)
    return _http_url(raw, f"{context}.{key}") if raw else ""


def _resolve_download_url(raw: Any, index_url: str, context: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        _fail(f"{context}.downloadUrl 不能为空")
    text = raw.strip()
    if len(text) > MAX_URL_LENGTH:
        _fail(f"{context}.downloadUrl 超过长度上限 {MAX_URL_LENGTH}")
    if text.startswith(("http://", "https://", "HTTP://", "HTTPS://")):
        return _http_url(text, f"{context}.downloadUrl")
    if not index_url:
        _fail(f"{context}.downloadUrl 为相对路径但缺少索引 URL")
    return _http_url(urljoin(index_url, text), f"{context}.downloadUrl")


def _normalize_sdk(value: Any, context: str) -> dict[str, str]:
    if value is None:
        return {"backend": "", "frontend": ""}
    if not isinstance(value, dict):
        _fail(f"{context}.sdk 必须是对象")
    backend = value.get("backend")
    frontend = value.get("frontend")
    for key, item in (("backend", backend), ("frontend", frontend)):
        if item is not None and (not isinstance(item, str) or len(item.strip()) > MAX_SPECIFIER_LENGTH):
            _fail(f"{context}.sdk.{key} 必须是长度不超过 {MAX_SPECIFIER_LENGTH} 的字符串")
    return {
        "backend": str(backend or "").strip(),
        "frontend": str(frontend or "").strip(),
    }


def _normalize_signature(value: Any, context: str) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        _fail(f"{context}.signature 必须是对象")
    result: dict[str, str] = {}
    for key in ("algorithm", "keyId", "value"):
        raw = value.get(key)
        if not isinstance(raw, str) or not raw.strip():
            _fail(f"{context}.signature.{key} 必须是非空字符串")
        if len(raw) > MAX_TEXT_LENGTH:
            _fail(f"{context}.signature.{key} 超过长度上限 {MAX_TEXT_LENGTH}")
        result[key] = raw.strip()
    return result


def _normalize_version(item: Any, index_url: str, context: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        _fail(f"{context} 必须是对象")
    version_text = _required_str(item, "version", context, max_length=64)
    try:
        Version(version_text)
    except InvalidVersion:
        _fail(f"{context}.version {version_text!r} 不是合法的 PEP 440 版本号")
    sha256 = _required_str(item, "sha256", context, max_length=64)
    if not HASH_PATTERN.match(sha256):
        _fail(f"{context}.sha256 必须是 64 位十六进制摘要")
    size = item.get("size", 0)
    if size is None:
        size = 0
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        _fail(f"{context}.size 必须是非负整数")
    permissions_raw = item.get("permissions")
    permissions = _string_list(permissions_raw, "permissions", context)
    for name in permissions:
        if not is_valid_declared_permission_name(name):
            _fail(f"{context}.permissions 含非法权限名：{name!r}")
    deprecated = item.get("deprecated", False)
    if not isinstance(deprecated, bool):
        _fail(f"{context}.deprecated 必须是布尔值")
    return {
        "version": version_text,
        "host": _optional_str(item, "host", context, max_length=MAX_SPECIFIER_LENGTH),
        "sdk": _normalize_sdk(item.get("sdk"), context),
        "published_at": _optional_str(item, "publishedAt", context, max_length=64),
        "size": int(size),
        "sha256": sha256.lower(),
        "signature": _normalize_signature(item.get("signature"), context),
        "download_url": _resolve_download_url(item.get("downloadUrl"), index_url, context),
        "permissions": permissions,
        "changelog": _bounded_bytes(item, "changelog", context, limit=MAX_CHANGELOG_BYTES),
        "deprecated": deprecated,
    }


def _normalize_plugin(item: Any, index_url: str, index: int) -> dict[str, Any]:
    context = f"plugins[{index}]"
    if not isinstance(item, dict):
        _fail(f"{context} 必须是对象")
    package_id = _required_str(item, "id", context, max_length=MAX_PACKAGE_ID_LENGTH)
    if not ID_PATTERN.match(package_id):
        _fail(f"{context}.id {package_id!r} 不合法：须匹配 ^[a-z][a-z0-9_-]*$")
    raw_versions = item.get("versions")
    if not isinstance(raw_versions, list) or not raw_versions:
        _fail(f"{context}.versions 必须是非空数组")
    if len(raw_versions) > MAX_VERSIONS:
        _fail(f"{context}.versions 数量超过上限 {MAX_VERSIONS}")
    versions = [
        _normalize_version(raw, index_url, f"{context}.versions[{version_index}]")
        for version_index, raw in enumerate(raw_versions)
    ]
    version_names = {entry["version"] for entry in versions}
    latest = _optional_str(item, "latest", context, max_length=64) or versions[0]["version"]
    if latest not in version_names:
        _fail(f"{context}.latest {latest!r} 不在 versions 中")
    return {
        "id": package_id,
        "name": _required_str(item, "name", context, max_length=MAX_NAME_LENGTH),
        "summary": _optional_str(item, "summary", context, max_length=MAX_SUMMARY_LENGTH),
        "description": _bounded_bytes(item, "description", context, limit=MAX_DESCRIPTION_BYTES),
        "categories": _string_list(item.get("categories"), "categories", context),
        "tags": _string_list(item.get("tags"), "tags", context),
        "author": _optional_str(item, "author", context, max_length=128),
        "license": _optional_str(item, "license", context, max_length=64),
        "icon": _optional_str(item, "icon", context, max_length=512),
        "homepage": _optional_http_url(item, "homepage", context),
        "repository": _optional_http_url(item, "repository", context),
        "latest": latest,
        "versions": versions,
    }


def parse_index(payload: Any, index_url: str = "") -> dict[str, Any]:
    """解析并校验索引 JSON 对象，返回归一化结构（``plugins`` 为插件列表）。"""

    if not isinstance(payload, dict):
        _fail("索引顶层必须是 JSON 对象")
    schema_version = payload.get("schemaVersion")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        _fail("索引缺少整数字段 schemaVersion")
    if schema_version != SCHEMA_VERSION:
        _fail(f"索引 schemaVersion={schema_version} 不受支持（仅支持 {SCHEMA_VERSION}）")
    if index_url:
        _http_url(index_url, "indexUrl")
    raw_plugins = payload.get("plugins")
    if not isinstance(raw_plugins, list):
        _fail("索引缺少 plugins 数组")
    if len(raw_plugins) > MAX_PLUGINS:
        _fail(f"索引 plugins 数量超过上限 {MAX_PLUGINS}")
    plugins: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_plugins):
        plugin = _normalize_plugin(item, index_url, index)
        if plugin["id"] in seen:
            _fail(f"plugins[{index}].id {plugin['id']!r} 重复")
        seen.add(plugin["id"])
        plugins.append(plugin)
    source_raw = payload.get("source")
    source: dict[str, str] = {"id": "", "name": ""}
    if source_raw is not None:
        if not isinstance(source_raw, dict):
            _fail("索引 source 必须是对象")
        source = {
            "id": _optional_str(source_raw, "id", "source", max_length=128),
            "name": _optional_str(source_raw, "name", "source", max_length=MAX_NAME_LENGTH),
        }
    return {
        "schemaVersion": SCHEMA_VERSION,
        "source": source,
        "generated_at": _optional_str(payload, "generatedAt", "index", max_length=64),
        "plugins": plugins,
    }
