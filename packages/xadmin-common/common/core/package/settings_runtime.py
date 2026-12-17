#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包配置 Schema 的运行期读取、类型收敛与敏感值掩码（复用既有配置缓存链）。"""

from __future__ import annotations

import copy
import math
from typing import Any

from common.utils import get_logger

from .settings_schema import (
    PackageSettingsSchema,
    SettingSchemaEntry,
    SettingValueError,
)

logger = get_logger(__name__)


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
    """按条目类型与枚举校验并返回归一化值。"""
    normalized = coerce_setting_value(entry, value)
    if entry.enum and not any(_same_value(item, normalized) for item in entry.enum):
        raise SettingValueError(f"配置 {entry.key} 的值 {value!r} 不在枚举 {list(entry.enum)} 内")
    return normalized


def _same_value(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same_value(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict) and isinstance(right, dict):
        return set(left) == set(right) and all(_same_value(left[key], right[key]) for key in left)
    return type(left) is type(right) and left == right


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


def get_package_setting(
    schema: PackageSettingsSchema,
    key: str,
    *,
    config: Any = None,
    mask_secret: bool = False,
    strict: bool = False,
) -> Any:
    """按 Schema 读取配置键的 typed 值（复用 ``SysConfig`` 缓存链；支持存量别名）。"""
    entry = schema.get(key)
    if entry is None:
        raise KeyError(f"配置键 {key} 未在配置 Schema 中声明")
    default = copy.deepcopy(entry.default) if entry.has_default else None
    if config is None:
        from common.core.config import SysConfig

        source: Any = SysConfig
    else:
        source = config
    raw = source.get_value(entry.storage_key, default)
    if raw is None:
        raw = default
    try:
        value = validate_setting_value(entry, raw)
    except SettingValueError:
        if strict:
            raise
        logger.warning(
            "setting %s value does not match settings schema type %s; fallback to default",
            entry.storage_key,
            entry.type,
        )
        value = _fallback_default(entry)
    if mask_secret:
        return mask_setting_value(entry, value)
    return value
