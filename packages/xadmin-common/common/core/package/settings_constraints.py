#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包配置 Schema 的值约束节点解析与校验。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

SETTINGS_SCHEMA_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object"})
VALUE_NODE_KEYS = frozenset(
    {
        "type",
        "description",
        "items",
        "properties",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
    }
)


class SettingsValueSchemaError(ValueError):
    """值约束节点解析失败。"""


@dataclass(frozen=True)
class SettingValueSchema:
    """一个值约束节点。"""

    type: str
    description: str = ""
    items: SettingValueSchema | None = None
    properties: tuple[tuple[str, SettingValueSchema], ...] = ()
    minimum: int | float | None = None
    maximum: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    pattern: str = ""

    def property_map(self) -> dict[str, SettingValueSchema]:
        return dict(self.properties)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type}
        if self.description:
            data["description"] = self.description
        if self.items is not None:
            data["items"] = self.items.to_dict()
        if self.properties:
            data["properties"] = {key: node.to_dict() for key, node in self.properties}
        if self.minimum is not None:
            data["minimum"] = self.minimum
        if self.maximum is not None:
            data["maximum"] = self.maximum
        if self.min_length is not None:
            data["minLength"] = self.min_length
        if self.max_length is not None:
            data["maxLength"] = self.max_length
        if self.pattern:
            data["pattern"] = self.pattern
        return data


def matches_setting_type(type_name: str, value: Any) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    return False


def _parse_bounds(raw: dict[str, Any], field: str, context: str, label: str) -> Any:
    if field not in raw:
        return None
    value = raw[field]
    if (
        value is None
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise SettingsValueSchemaError(f"{label} 的 {context}.{field} 必须是有限数字")
    return value


def _parse_length(raw: dict[str, Any], field: str, context: str, label: str) -> int | None:
    if field not in raw:
        return None
    value = raw[field]
    if value is None or isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SettingsValueSchemaError(f"{label} 的 {context}.{field} 必须是非负整数")
    return value


def _parse_pattern(raw: dict[str, Any], context: str, label: str) -> str:
    if "pattern" not in raw:
        return ""
    value = raw["pattern"]
    if not isinstance(value, str) or not value:
        raise SettingsValueSchemaError(f"{label} 的 {context}.pattern 必须是非空字符串")
    try:
        re.compile(value)
    except re.error as exc:
        raise SettingsValueSchemaError(f"{label} 的 {context}.pattern 不是合法正则：{exc}") from exc
    return value


def _parse_properties(raw: dict[str, Any], context: str, label: str) -> tuple[tuple[str, SettingValueSchema], ...]:
    if "properties" not in raw:
        return ()
    value = raw["properties"]
    if not isinstance(value, dict):
        raise SettingsValueSchemaError(f"{label} 的 {context}.properties 必须是 JSON 对象")
    properties: list[tuple[str, SettingValueSchema]] = []
    for prop_key, prop_raw in value.items():
        if not isinstance(prop_key, str) or not prop_key.strip():
            raise SettingsValueSchemaError(f"{label} 的 {context}.properties 键必须是非空字符串")
        if not isinstance(prop_raw, dict):
            raise SettingsValueSchemaError(f"{label} 的 {context}.properties.{prop_key} 必须是 JSON 对象")
        properties.append((prop_key, parse_value_schema(prop_raw, f"{context}.properties.{prop_key}", label)))
    return tuple(properties)


def _parse_items(raw: dict[str, Any], context: str, label: str) -> SettingValueSchema | None:
    if "items" not in raw:
        return None
    value = raw["items"]
    if not isinstance(value, dict):
        raise SettingsValueSchemaError(f"{label} 的 {context}.items 必须是 JSON 对象")
    return parse_value_schema(value, f"{context}.items", label)


def parse_value_schema(raw: dict[str, Any], context: str, label: str) -> SettingValueSchema:
    """解析单个值约束节点（拒绝未知字段与类型不匹配的约束）。"""
    unknown = sorted(set(raw) - VALUE_NODE_KEYS)
    if unknown:
        raise SettingsValueSchemaError(f"{label} 的 {context} 包含未知字段：{'、'.join(unknown)}")
    type_name = raw.get("type")
    if not isinstance(type_name, str) or type_name not in SETTINGS_SCHEMA_TYPES:
        choices = " / ".join(sorted(SETTINGS_SCHEMA_TYPES))
        raise SettingsValueSchemaError(f"{label} 的 {context}.type 不合法：仅支持 {choices}")
    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        raise SettingsValueSchemaError(f"{label} 的 {context}.description 必须是字符串")
    numeric = type_name in ("integer", "number")
    is_string = type_name == "string"
    if ("minimum" in raw or "maximum" in raw) and not numeric:
        raise SettingsValueSchemaError(f"{label} 的 {context} 仅 integer / number 可声明 minimum / maximum")
    minimum = _parse_bounds(raw, "minimum", context, label) if numeric else None
    maximum = _parse_bounds(raw, "maximum", context, label) if numeric else None
    if minimum is not None and maximum is not None and minimum > maximum:
        raise SettingsValueSchemaError(f"{label} 的 {context} minimum 不得大于 maximum")
    if ("minLength" in raw or "maxLength" in raw) and not is_string:
        raise SettingsValueSchemaError(f"{label} 的 {context} 仅 string 可声明 minLength / maxLength")
    min_length = _parse_length(raw, "minLength", context, label) if is_string else None
    max_length = _parse_length(raw, "maxLength", context, label) if is_string else None
    if min_length is not None and max_length is not None and min_length > max_length:
        raise SettingsValueSchemaError(f"{label} 的 {context} minLength 不得大于 maxLength")
    if "pattern" in raw and not is_string:
        raise SettingsValueSchemaError(f"{label} 的 {context} 仅 string 可声明 pattern")
    pattern = _parse_pattern(raw, context, label) if is_string else ""
    if "items" in raw and type_name != "array":
        raise SettingsValueSchemaError(f"{label} 的 {context} 仅 array 可声明 items")
    items = _parse_items(raw, context, label) if type_name == "array" else None
    if "properties" in raw and type_name != "object":
        raise SettingsValueSchemaError(f"{label} 的 {context} 仅 object 可声明 properties")
    properties = _parse_properties(raw, context, label) if type_name == "object" else ()
    return SettingValueSchema(
        type=type_name,
        description=(description or "").strip(),
        items=items,
        properties=properties,
        minimum=minimum,
        maximum=maximum,
        min_length=min_length,
        max_length=max_length,
        pattern=pattern,
    )


def value_schema_problem(node: SettingValueSchema, value: Any, label: str) -> str:
    """按值约束节点校验已收敛的值；通过返回空串，失败返回中文问题描述。"""
    if not matches_setting_type(node.type, value):
        return f"配置 {label} 的值不符合 Schema 类型 {node.type}"
    if node.type in ("integer", "number"):
        if node.minimum is not None and value < node.minimum:
            return f"配置 {label} 的值 {value!r} 小于最小值 {node.minimum}"
        if node.maximum is not None and value > node.maximum:
            return f"配置 {label} 的值 {value!r} 大于最大值 {node.maximum}"
    if node.type == "string":
        if node.min_length is not None and len(value) < node.min_length:
            return f"配置 {label} 的长度 {len(value)} 小于最小长度 {node.min_length}"
        if node.max_length is not None and len(value) > node.max_length:
            return f"配置 {label} 的长度 {len(value)} 大于最大长度 {node.max_length}"
        if node.pattern and re.search(node.pattern, value) is None:
            return f"配置 {label} 的值不匹配正则 {node.pattern!r}"
    if node.type == "array" and node.items is not None:
        for index, item in enumerate(value):
            problem = value_schema_problem(node.items, item, f"{label}[{index}]")
            if problem:
                return problem
    if node.type == "object":
        for key, child in node.properties:
            if key in value:
                problem = value_schema_problem(child, value[key], f"{label}.{key}")
                if problem:
                    return problem
    return ""
