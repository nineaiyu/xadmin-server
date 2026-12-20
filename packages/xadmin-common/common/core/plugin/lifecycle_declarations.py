#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程声明式注册解析：``on_load`` / ``on_enable`` 返回值中的扩展点 / 能力 / 事件订阅.

声明 payload 为 JSON 对象，可同时携带三类数组（缺省视为空）::

    {
        "extensions": [{"point_id": "...", "contribution_id": "...", "handler": "..."}],
        "capabilities": [{"name": "...", "provider": "..."}],
        "events": [{"event": "acme.demo", "handler": "on_demo", "priority": 0}],
    }

本模块只做形状与类型校验（非法声明 / 同一声明内重复键均抛 ``ValueError``，错误信息带插件
与条目下标；跨 ``on_load`` / ``on_enable`` 的同键由生命周期层按覆盖 / 合并语义处理）；
权限校验与宿主代理注册由 ``lifecycle_subprocess.apply_declaration_payload`` 经
``PluginContext`` 完成。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _declaration_text(item: Mapping[str, Any], field: str, *, label: str) -> str:
    value = item.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 的 {field} 必须是非空字符串")
    return value


def _declaration_version(item: Mapping[str, Any], label: str) -> str:
    version = item.get("version", "1")
    if not isinstance(version, str) or not version:
        raise ValueError(f"{label} 的 version 必须是非空字符串")
    return version


def _declaration_metadata(item: Mapping[str, Any], label: str) -> dict[str, Any] | None:
    metadata = item.get("metadata")
    if metadata is None:
        return None
    if not isinstance(metadata, Mapping):
        raise ValueError(f"{label} 的 metadata 必须是对象")
    return dict(metadata)


def _declaration_replace(item: Mapping[str, Any], label: str) -> bool:
    replace = item.get("replace", False)
    if not isinstance(replace, bool):
        raise ValueError(f"{label} 的 replace 必须是布尔值")
    return replace


def _declaration_priority(item: Mapping[str, Any], label: str) -> int:
    priority = item.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValueError(f"{label} 的 priority 必须是整数")
    return priority


def _parse_extension_declarations(package_id: str, raw: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise ValueError(f"插件 {package_id} 声明字段 extensions 必须是数组")
    parsed: dict[tuple[str, str], dict[str, Any]] = {}
    for index, item in enumerate(raw):
        label = f"插件 {package_id} extensions[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} 必须是对象")
        point_id = _declaration_text(item, "point_id", label=label)
        contribution_id = _declaration_text(item, "contribution_id", label=label)
        handler = _declaration_text(item, "handler", label=label)
        key = (point_id, contribution_id)
        if key in parsed:
            raise ValueError(
                f"{label} 声明冲突：重复的扩展点贡献 (point_id, contribution_id)={key!r}（同一声明中不得重复）"
            )
        parsed[key] = {
            "point_id": point_id,
            "contribution_id": contribution_id,
            "handler": handler,
            "priority": _declaration_priority(item, label),
            "version": _declaration_version(item, label),
            "metadata": _declaration_metadata(item, label),
            "replace": _declaration_replace(item, label),
        }
    return parsed


def _parse_capability_declarations(package_id: str, raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise ValueError(f"插件 {package_id} 声明字段 capabilities 必须是数组")
    parsed: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw):
        label = f"插件 {package_id} capabilities[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} 必须是对象")
        name = _declaration_text(item, "name", label=label)
        provider = _declaration_text(item, "provider", label=label)
        if name in parsed:
            raise ValueError(f"{label} 声明冲突：重复的能力名 name={name!r}（同一声明中不得重复）")
        parsed[name] = {
            "name": name,
            "provider": provider,
            "version": _declaration_version(item, label),
            "metadata": _declaration_metadata(item, label),
            "replace": _declaration_replace(item, label),
        }
    return parsed


def _parse_event_declarations(package_id: str, raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise ValueError(f"插件 {package_id} 声明字段 events 必须是数组")
    parsed: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw):
        label = f"插件 {package_id} events[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} 必须是对象")
        event = _declaration_text(item, "event", label=label)
        handler = _declaration_text(item, "handler", label=label)
        if event in parsed:
            raise ValueError(f"{label} 声明冲突：重复的事件名 event={event!r}（同一声明中不得重复）")
        parsed[event] = {
            "event": event,
            "handler": handler,
            "priority": _declaration_priority(item, label),
        }
    return parsed


def parse_contribution_declarations(
    package_id: str,
    payload: Any,
) -> tuple[
    dict[tuple[str, str], dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    """解析 ``on_load`` / ``on_enable`` 返回值中的扩展点 / 能力 / 事件声明（非对象视为无声明）。"""
    if not isinstance(payload, Mapping):
        return {}, {}, {}
    extensions = _parse_extension_declarations(package_id, payload.get("extensions"))
    capabilities = _parse_capability_declarations(package_id, payload.get("capabilities"))
    events = _parse_event_declarations(package_id, payload.get("events"))
    return extensions, capabilities, events
