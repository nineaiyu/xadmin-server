#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""MCP 工具 ``inputSchema`` 有界化（自 ``mcp_client`` 拆出，纯变换无传输依赖）。

快照的 ``input_schema`` 要喂给 LLM 工具目录，必须收敛体积与形态：

- 白名单化：只留对 LLM 有用且无递归风险的关键字，``$ref`` / ``definitions`` /
  ``oneOf`` / ``allOf`` / ``anyOf`` / ``not`` / ``if`` / ``patternProperties`` 一律剔除；
- 尺寸三级降级：超 ``MAX_SCHEMA_BYTES`` 先剥 description，仍超则拍平为「参数名 + 类型」；
- 任一降级发生即置 ``truncated``，快照据此标记 ``schema_truncated``。
"""

import json
from typing import Any

#: 每工具 input_schema 序列化尺寸上限
MAX_SCHEMA_BYTES = 8 * 1024
#: 单个 object 节点 properties 键数上限
MAX_SCHEMA_PROPERTIES = 32
#: enum 取值个数上限
MAX_SCHEMA_ENUM = 50
#: 嵌套深度上限（超深回落为不透明 object；$ref 已剔除，深度是最后一道递归防线）
MAX_SCHEMA_DEPTH = 4
#: 单条 description 截断长度（描述是 schema 体积的主要来源）
MAX_SCHEMA_DESCRIPTION = 200
#: 白名单关键字：只保留对 LLM 有用且无递归风险的字段；
#: $ref/definitions/oneOf/allOf/anyOf/not/if/patternProperties 等一律剔除
SCHEMA_KEEP_KEYS = ("type", "description", "enum", "properties", "required")


def _schema_bytes(schema: dict[str, Any]) -> int:
    return len(json.dumps(schema, ensure_ascii=False, default=str).encode("utf-8"))


def _sanitize_schema_node(node: Any, depth: int, flags: dict[str, Any]) -> Any:
    """递归白名单化单个 schema 节点：只留 LLM 友好关键字，additionalProperties 一律 False。

    为什么不做完整 JSON Schema 透传：第三方 inputSchema 可能携带 $ref/definitions
    （递归引用，喂给 LLM 既费 token 又可能让模型生成不可解析输出）、oneOf/allOf
    （分支组合语义对 function calling 无意义）以及超深嵌套——白名单化是最保守且
    可预期的收敛方式；被剔除的关键字只影响「描述精度」，不影响「能调用」。
    """
    truncated = False
    if depth > MAX_SCHEMA_DEPTH:
        flags["truncated"] = True
        return {"type": "object"}
    if not isinstance(node, dict):
        return {}
    out: dict[str, Any] = {}
    kind = node.get("type")
    if isinstance(kind, str) and kind:
        out["type"] = kind
    elif isinstance(kind, list) and kind:
        out["type"] = [str(item) for item in kind if isinstance(item, str)]
    description = node.get("description")
    if isinstance(description, str) and description.strip():
        out["description"] = description.strip()[:MAX_SCHEMA_DESCRIPTION]
    enum_values = node.get("enum")
    if isinstance(enum_values, list) and enum_values:
        scalars = [item for item in enum_values if isinstance(item, (str, int, float, bool))]
        if len(scalars) > MAX_SCHEMA_ENUM:
            scalars = scalars[:MAX_SCHEMA_ENUM]
            truncated = True
        out["enum"] = scalars
    raw_properties = node.get("properties")
    if isinstance(raw_properties, dict) and raw_properties:
        properties = {}
        for index, (name, rule) in enumerate(raw_properties.items()):
            if index >= MAX_SCHEMA_PROPERTIES:
                truncated = True
                break
            properties[str(name)] = _sanitize_schema_node(rule, depth + 1, flags)
        out["properties"] = properties
        raw_required = node.get("required")
        if isinstance(raw_required, list) and raw_required:
            # required 与（截断后的）properties 对齐：模型无法提供目录里没有的参数
            names = {str(item) for item in raw_required if isinstance(item, str)}
            required = [str(item) for item in raw_required if isinstance(item, str) and item in properties]
            if len(names) > len(required):
                truncated = True
            out["required"] = required[:MAX_SCHEMA_PROPERTIES]
    # object 节点一律收口为封闭 schema：明确告诉模型「只接受列出的参数」
    if out.get("type") == "object" or "properties" in out:
        out["additionalProperties"] = False
    if truncated:
        flags["truncated"] = True
    return out


def _strip_schema_descriptions(node: Any) -> Any:
    """尺寸降级第一步：递归剥 description（保留结构与类型）。"""
    if isinstance(node, dict):
        return {key: _strip_schema_descriptions(value) for key, value in node.items() if key != "description"}
    if isinstance(node, list):
        return [_strip_schema_descriptions(item) for item in node]
    return node


def _flatten_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """尺寸降级第二步（保底）：只留顶层参数名 + 类型（32 键上限下必然 ≤ 8KB）。"""
    properties = schema.get("properties")
    flat_properties = {}
    if isinstance(properties, dict):
        for name, rule in properties.items():
            flat_properties[str(name)] = (
                {"type": rule.get("type")} if isinstance(rule, dict) and rule.get("type") else {}
            )
    flat: dict[str, Any] = {"type": "object", "properties": flat_properties, "additionalProperties": False}
    if schema.get("required"):
        flat["required"] = schema["required"]
    return flat


def bound_input_schema(raw: Any) -> tuple[Any, ...]:
    """第三方 inputSchema → 有界白名单 schema。返回 ``(schema, truncated)``。

    三级收敛：白名单化（含 32 键 / 深度 / enum 上限）→ 超尺寸剥 description →
    仍超尺寸拍平为「参数名 + 类型」。任一降级发生即置 ``truncated``，快照据此
    标记 ``schema_truncated``，管理页可识别不完整 schema。
    """
    flags: dict[str, Any] = {"truncated": False}
    schema = _sanitize_schema_node(raw if isinstance(raw, dict) else {}, 0, flags)
    if _schema_bytes(schema) > MAX_SCHEMA_BYTES:
        flags["truncated"] = True
        schema = _strip_schema_descriptions(schema)
    if _schema_bytes(schema) > MAX_SCHEMA_BYTES:
        schema = _flatten_schema(schema)
    return schema, flags["truncated"]
