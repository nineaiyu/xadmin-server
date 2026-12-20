#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包配置 Schema 的运行期读取、类型收敛与敏感值掩码（复用既有配置缓存链）。"""

from __future__ import annotations

import copy
import math
import os
from typing import Any

from common.utils import get_logger

from .settings_constraints import value_schema_problem
from .settings_schema import (
    PackageSettingsSchema,
    SettingSchemaEntry,
    SettingValueError,
    _same_value,
)

logger = get_logger(__name__)

#: 区分「未保存」与已保存值的哨兵（仅用于不支持 get_data 的配置对象）
_UNSET = object()


def _type_error(entry: SettingSchemaEntry) -> SettingValueError:
    return SettingValueError(f"配置 {entry.key} 的值不符合 Schema 类型 {entry.type}")


def _coerce_bool(entry: SettingSchemaEntry, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off", ""):
            return False
    raise _type_error(entry)


def _coerce_int(entry: SettingSchemaEntry, value: Any) -> int:
    if isinstance(value, bool):
        raise _type_error(entry)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    raise _type_error(entry)


def _coerce_number(entry: SettingSchemaEntry, value: Any) -> float:
    if isinstance(value, bool):
        raise _type_error(entry)
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            raise _type_error(entry) from None
    else:
        raise _type_error(entry)
    if not math.isfinite(number):
        raise _type_error(entry)
    return number


def coerce_setting_value(entry: SettingSchemaEntry, value: Any) -> Any:
    if entry.type == "string":
        if isinstance(value, str):
            return value
        raise _type_error(entry)
    if entry.type == "boolean":
        return _coerce_bool(entry, value)
    if entry.type == "integer":
        return _coerce_int(entry, value)
    if entry.type == "number":
        return _coerce_number(entry, value)
    if entry.type == "array":
        if isinstance(value, list):
            return value
        raise _type_error(entry)
    if entry.type == "object":
        if isinstance(value, dict):
            return value
        raise _type_error(entry)
    raise _type_error(entry)


def validate_setting_value(entry: SettingSchemaEntry, value: Any) -> Any:
    """按条目类型、枚举与值约束校验并返回归一化值。"""
    normalized = coerce_setting_value(entry, value)
    if entry.enum and not any(_same_value(item, normalized) for item in entry.enum):
        raise SettingValueError(f"配置 {entry.key} 的值 {value!r} 不在枚举 {list(entry.enum)} 内")
    problem = value_schema_problem(entry.value_node(), normalized, entry.key)
    if problem:
        raise SettingValueError(problem)
    return normalized


def mask_setting_value(entry: SettingSchemaEntry, value: Any) -> Any:
    """密钥条目的出口掩码（复用凭据治理的 MASK / 声明键掩码口径）。"""
    if not entry.secret:
        return value
    from common.core.auth.credentials import MASK, is_sensitive_key, mask_sensitive_config_value

    if is_sensitive_key(entry.storage_key):
        return mask_sensitive_config_value(entry.storage_key, value)
    if value is None or value == "" or value == [] or value == {}:
        return value
    return MASK


def _fallback_default(entry: SettingSchemaEntry) -> Any:
    if not entry.has_default:
        return None
    return validate_setting_value(entry, copy.deepcopy(entry.default))


def _read_stored_value(source: Any, storage_key: str) -> Any:
    """读取库中已保存值；未保存返回 ``_UNSET``。优先用 ``get_data`` 区分缺席与默认值。"""

    get_data = getattr(source, "get_data", None)
    if callable(get_data):
        data = get_data(storage_key, None)
        if isinstance(data, dict) and data.get("key") == storage_key:
            return data.get("value", _UNSET)
        return _UNSET
    return source.get_value(storage_key, _UNSET)


def get_package_setting(
    schema: PackageSettingsSchema,
    key: str,
    *,
    config: Any = None,
    mask_secret: bool = False,
    strict: bool = False,
) -> Any:
    """按 Schema 读取配置键的 typed 值（复用 ``SysConfig`` 缓存链；支持存量别名）。

    配置键未在库中保存且条目声明了 ``env`` 时回退读取同名环境变量（按 Schema 类型收敛）；
    库中已保存值优先于环境变量与 Schema 默认值。
    """
    entry = schema.get(key)
    if entry is None:
        raise KeyError(f"配置键 {key} 未在配置 Schema 中声明")
    default = copy.deepcopy(entry.default) if entry.has_default else None
    if config is None:
        from common.core.config import SysConfig

        source: Any = SysConfig
    else:
        source = config
    stored = _read_stored_value(source, entry.storage_key)
    if stored is _UNSET or stored is None:
        if entry.env and entry.env in os.environ:
            raw: Any = os.environ[entry.env]
        else:
            raw = default
    else:
        raw = stored
    try:
        value = validate_setting_value(entry, raw)
    except SettingValueError:
        if strict:
            raise
        logger.warning(
            "配置 %s 的值不符合配置 Schema 类型 %s，已回退默认值",
            entry.storage_key,
            entry.type,
        )
        value = _fallback_default(entry)
    if mask_secret:
        return mask_setting_value(entry, value)
    return value
