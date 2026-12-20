#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程宿主 API 的配置 / 存储 / 词条处理器：契约摘要、按 Schema 读配置值、包存储与翻译.

所有处理都在宿主进程执行：``get_config`` / ``get_setting`` 校验 ``settings.read``；
存储读写经 :class:`PluginStorage` 按 ``data.read`` / ``data.write`` 校验并复用进程级
存储后端（ORM 后端下跨 worker 重启持久化）；``translate`` 为只读包内词条，无敏感权限。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from common.core.package import (
    get_package_setting,
    load_package_settings_schema,
)
from common.core.plugin.lifecycle_subprocess import build_context_payload, effective_module_root
from common.core.plugin.permissions import SETTINGS_READ, require_permission, security_scope

if TYPE_CHECKING:
    from common.core.plugin.context import PluginContext
    from common.core.plugin.lifecycle_models import PluginRecord


def _text(value: Any, field: str, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 的 {field} 必须是非空字符串")
    return value


def _optional_text(value: Any, field: str, *, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} 的 {field} 必须是字符串或 null")
    return value


def _int_param(params: Mapping[str, Any], field: str, default: int, *, label: str) -> int:
    value = params.get(field, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} 的 {field} 必须是非负整数")
    return value


def _handle_get_config(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> Any:
    """读取插件上下文 / 清单摘要（``settings.read``；配置值改用 ``get_setting``）."""
    with security_scope(context.security_context):
        require_permission(SETTINGS_READ)
    key = params.get("key")
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError("get_config 的 key 必须是非空字符串或 null")
    summary = build_context_payload(record.descriptor, root=effective_module_root(record))
    if key is None:
        return summary
    if key in summary:
        return summary[key]
    metadata = summary.get("metadata")
    if isinstance(metadata, Mapping) and key in metadata:
        return metadata[key]
    return params.get("default")


def _handle_get_setting(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> Any:
    """按本包 ``settingsSchema`` 声明的键读取生效配置值（库中保存值优先，其次 env / 默认值）."""
    label = "get_setting"
    key = _text(params.get("key"), "key", label=label)
    with security_scope(context.security_context):
        require_permission(SETTINGS_READ)
    schema = load_package_settings_schema(record.descriptor.manifest)
    if schema.get(key) is None:
        raise ValueError(f"配置键 {key} 未在插件 {record.descriptor.package_id} 的 settingsSchema 中声明")
    return get_package_setting(schema, key)


def _handle_storage_get(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> Any:
    label = "storage_get"
    collection = _text(params.get("collection"), "collection", label=label)
    key = _text(params.get("key"), "key", label=label)
    return context.storage.get(collection, key, params.get("default"))


def _handle_storage_set(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> dict[str, Any]:
    label = "storage_set"
    collection = _text(params.get("collection"), "collection", label=label)
    key = _text(params.get("key"), "key", label=label)
    value = params.get("value")
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} 的 value 必须是 JSON 对象")
    context.storage.set(collection, key, dict(value))
    return {"written": True, "collection": collection, "key": key}


def _handle_storage_delete(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> dict[str, Any]:
    label = "storage_delete"
    collection = _text(params.get("collection"), "collection", label=label)
    key = _text(params.get("key"), "key", label=label)
    deleted = bool(context.storage.delete(collection, key))
    return {"deleted": deleted}


def _handle_storage_list(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> Any:
    label = "storage_list"
    collection = _text(params.get("collection"), "collection", label=label)
    limit = _int_param(params, "limit", 100, label=label)
    offset = _int_param(params, "offset", 0, label=label)
    return context.storage.list(collection, limit=limit, offset=offset)


def _handle_translate(record: PluginRecord, context: PluginContext, params: Mapping[str, Any]) -> str:
    label = "translate"
    key = _text(params.get("key"), "key", label=label)
    default = _optional_text(params.get("default"), "default", label=label)
    language = _optional_text(params.get("language"), "language", label=label)
    return context.translate(key, default=default, language=language)


#: 数据类宿主方法 -> 处理器（供 ``lifecycle_host_api`` 注册分发）
DATA_HOST_HANDLERS: dict[str, Callable[[PluginRecord, PluginContext, Mapping[str, Any]], Any]] = {
    "get_config": _handle_get_config,
    "get_setting": _handle_get_setting,
    "storage_get": _handle_storage_get,
    "storage_set": _handle_storage_set,
    "storage_delete": _handle_storage_delete,
    "storage_list": _handle_storage_list,
    "translate": _handle_translate,
}
