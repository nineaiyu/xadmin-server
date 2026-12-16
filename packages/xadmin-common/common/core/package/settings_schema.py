#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包配置 Schema（``settings.schema.json``）解析、校验与运行期读取辅助。

Schema 只描述包使用的既有配置键（类型 / 默认值 / 枚举 / 是否密钥 / 是否需重启 /
环境变量名），**不另建配置存储**：键通过 ``key`` 直接映射既有 ``SystemConfig`` /
``SysConfig`` 缓存与加密、掩码链路。存量键保持原名；新增键按
``<package>.<module>.<key>`` 命名（点分）在后续版本演进。
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.settings_contract import KERNEL_SETTINGS
from common.utils import get_logger

if TYPE_CHECKING:
    from .models import PackageManifest
    from .registry import Problem

logger = get_logger(__name__)

SETTINGS_SCHEMA_FILENAME = "settings.schema.json"
SETTINGS_SCHEMA_VERSION = 1
SETTINGS_SCHEMA_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object"})

_TOP_LEVEL_KEYS = frozenset({"version", "entries"})
_ENTRY_KEYS = frozenset(
    {"key", "type", "title", "description", "default", "enum", "secret", "requiresRestart", "env", "module"}
)
_LEGACY_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
_DOTTED_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*){2}$")
_ENV_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
_MODULE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class SettingsSchemaError(ValueError):
    """配置 Schema 读取 / 解析 / 校验失败（携带问题码 ``code``）。"""

    def __init__(self, message: str, code: str = "XADM-PKG-102") -> None:
        super().__init__(message)
        self.code = code


class SettingValueError(ValueError):
    pass


@dataclass(frozen=True)
class SettingSchemaEntry:
    key: str
    type: str
    title: str = ""
    description: str = ""
    has_default: bool = False
    default: Any = None
    enum: tuple[Any, ...] = ()
    secret: bool = False
    requires_restart: bool = False
    env: str = ""
    module: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "type": self.type,
            "secret": self.secret,
            "requiresRestart": self.requires_restart,
        }
        if self.title:
            payload["title"] = self.title
        if self.description:
            payload["description"] = self.description
        if self.has_default:
            payload["default"] = copy.deepcopy(self.default)
        if self.enum:
            payload["enum"] = [copy.deepcopy(item) for item in self.enum]
        if self.env:
            payload["env"] = self.env
        if self.module:
            payload["module"] = self.module
        return payload


@dataclass(frozen=True)
class PackageSettingsSchema:
    version: int
    entries: tuple[SettingSchemaEntry, ...]
    source: str = ""

    def get(self, key: str) -> SettingSchemaEntry | None:
        for entry in self.entries:
            if entry.key == key:
                return entry
        return None

    def summary(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "count": len(self.entries),
            "entries": [entry.to_dict() for entry in self.entries],
        }


def _matches_type(type_name: str, value: Any) -> bool:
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


def _enum_contains(enum: tuple[Any, ...], value: Any) -> bool:
    return any(_same_value(item, value) for item in enum)


def _entry_text(raw: dict[str, Any], field: str, context: str, label: str) -> str:
    value = raw.get(field)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SettingsSchemaError(f"{label} 的 {context}.{field} 必须是字符串")
    return value.strip()


def _entry_flag(raw: dict[str, Any], field: str, context: str, label: str) -> bool:
    value = raw.get(field, False)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise SettingsSchemaError(f"{label} 的 {context}.{field} 必须是布尔值")
    return value


def _parse_enum(raw: dict[str, Any], type_name: str, context: str, label: str) -> tuple[Any, ...]:
    if "enum" not in raw:
        return ()
    items = raw.get("enum")
    if not isinstance(items, list) or not items:
        raise SettingsSchemaError(f"{label} 的 {context}.enum 必须是非空数组")
    values: list[Any] = []
    for index, item in enumerate(items):
        if not _matches_type(type_name, item):
            raise SettingsSchemaError(f"{label} 的 {context}.enum[{index}] 与类型 {type_name} 不匹配")
        if any(_same_value(item, existing) for existing in values):
            raise SettingsSchemaError(f"{label} 的 {context}.enum 含重复值")
        values.append(item)
    return tuple(values)


def _parse_entry(raw: Any, index: int, label: str) -> SettingSchemaEntry:
    context = f"entries[{index}]"
    if not isinstance(raw, dict):
        raise SettingsSchemaError(f"{label} 的 {context} 必须是 JSON 对象")
    unknown = sorted(set(raw) - _ENTRY_KEYS)
    if unknown:
        raise SettingsSchemaError(f"{label} 的 {context} 包含未知字段：{'、'.join(unknown)}")
    key = raw.get("key")
    if not isinstance(key, str) or not key.strip():
        raise SettingsSchemaError(f"{label} 的 {context} 缺少必填字段 key")
    key = key.strip()
    if not (_LEGACY_KEY_PATTERN.match(key) or _DOTTED_KEY_PATTERN.match(key)):
        raise SettingsSchemaError(
            f"{label} 的 {context}.key {key!r} 不合法：须为存量键（大写/数字/下划线）或 <package>.<module>.<key> 形式"
        )
    type_name = raw.get("type")
    if not isinstance(type_name, str) or type_name not in SETTINGS_SCHEMA_TYPES:
        choices = " / ".join(sorted(SETTINGS_SCHEMA_TYPES))
        raise SettingsSchemaError(f"{label} 的 {context}.type 不合法：仅支持 {choices}")
    has_default = "default" in raw
    default = raw.get("default")
    if has_default and not _matches_type(type_name, default):
        raise SettingsSchemaError(f"{label} 的 {context}.default 与类型 {type_name} 不匹配")
    enum = _parse_enum(raw, type_name, context, label)
    if has_default and enum and not _enum_contains(enum, default):
        raise SettingsSchemaError(f"{label} 的 {context}.default 不在 enum 允许值内")
    env = _entry_text(raw, "env", context, label)
    if env and not _ENV_PATTERN.match(env):
        raise SettingsSchemaError(f"{label} 的 {context}.env {env!r} 不合法：须匹配 ^[A-Z][A-Z0-9_]*$")
    module = _entry_text(raw, "module", context, label)
    if module and not _MODULE_PATTERN.match(module):
        raise SettingsSchemaError(f"{label} 的 {context}.module {module!r} 不合法：须匹配 ^[a-z][a-z0-9_]*$")
    return SettingSchemaEntry(
        key=key,
        type=type_name,
        title=_entry_text(raw, "title", context, label),
        description=_entry_text(raw, "description", context, label),
        has_default=has_default,
        default=copy.deepcopy(default) if has_default else None,
        enum=enum,
        secret=_entry_flag(raw, "secret", context, label),
        requires_restart=_entry_flag(raw, "requiresRestart", context, label),
        env=env,
        module=module,
    )


def parse_settings_schema(data: Any, source: str = "") -> PackageSettingsSchema:
    """解析并严格校验配置 Schema 字典（拒绝未知字段 / 非法类型 / 重复 key）。"""
    label = source or SETTINGS_SCHEMA_FILENAME
    if not isinstance(data, dict):
        raise SettingsSchemaError(f"{label} 顶层必须是 JSON 对象")
    unknown = sorted(set(data) - _TOP_LEVEL_KEYS)
    if unknown:
        raise SettingsSchemaError(f"{label} 包含未知字段：{'、'.join(unknown)}")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise SettingsSchemaError(f"{label} 缺少必填整数字段 version")
    if version != SETTINGS_SCHEMA_VERSION:
        raise SettingsSchemaError(f"{label} 的 version={version} 不受支持（仅支持 {SETTINGS_SCHEMA_VERSION}）")
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise SettingsSchemaError(f"{label} 的 entries 必须是非空数组")
    entries: list[SettingSchemaEntry] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_entries):
        entry = _parse_entry(raw, index, label)
        if entry.key in seen:
            raise SettingsSchemaError(f"{label} 的配置键重复声明：{entry.key}")
        seen.add(entry.key)
        entries.append(entry)
    return PackageSettingsSchema(version=version, entries=tuple(entries), source=source)


def _safe_relative_path(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return ".." not in normalized.split("/")


def _schema_target(manifest: PackageManifest) -> Path:
    relative = manifest.backend.settings_schema
    if not relative:
        raise SettingsSchemaError("清单未声明 backend.settingsSchema", "XADM-PKG-101")
    if not _safe_relative_path(relative):
        raise SettingsSchemaError(
            f"backend.settingsSchema {relative!r} 必须是安全的相对路径（禁绝对路径与 '..'）", "XADM-PKG-105"
        )
    root = Path(str(manifest.root or Path.cwd())).resolve()
    target = (root / relative).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise SettingsSchemaError(f"backend.settingsSchema {relative!r} 越出包根目录", "XADM-PKG-105") from exc
    if not target.is_file():
        raise SettingsSchemaError(f"配置 Schema 文件不存在：{relative}", "XADM-PKG-101")
    return target


def load_settings_schema(path: str | Path) -> PackageSettingsSchema:
    """读取单个配置 Schema 文件（不存在 / 坏 JSON 报 101，结构非法报 102）。"""
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise SettingsSchemaError(f"无法读取配置 Schema {target}：{exc}", "XADM-PKG-101") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SettingsSchemaError(f"{target} 不是合法 JSON：{exc}", "XADM-PKG-101") from exc
    return parse_settings_schema(data, source=str(target))


def load_package_settings_schema(manifest: PackageManifest) -> PackageSettingsSchema:
    """按清单声明加载配置 Schema（安全相对路径 + 不越出包根）。"""
    return load_settings_schema(_schema_target(manifest))


def package_settings_schema_summary(manifest: PackageManifest) -> dict[str, Any]:
    """包配置 Schema 的只读摘要（含清单声明路径）。"""
    schema = load_package_settings_schema(manifest)
    summary = schema.summary()
    summary["path"] = manifest.backend.settings_schema
    return summary


def _problem(code: str, message: str, *, package: str = "", module: str = "") -> Problem:
    from .registry import Problem

    return Problem(code=code, message=message, package=package, module=module)


def _known_config_keys(manifest: PackageManifest) -> set[str]:
    keys = set(KERNEL_SETTINGS)
    root = Path(str(manifest.root or Path.cwd())).resolve()
    for seed in manifest.seeds:
        if not _safe_relative_path(seed):
            continue
        candidate = (root / seed / "manifest.json").resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if not candidate.is_file():
            continue
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        declared = payload.get("config_keys") if isinstance(payload, dict) else None
        if isinstance(declared, list):
            keys.update(item for item in declared if isinstance(item, str))
    return keys


def validate_manifest_settings_schema(manifest: PackageManifest) -> list[Problem]:
    """校验清单声明的 ``backend.settingsSchema`` 文件与条目一致性。"""
    relative = manifest.backend.settings_schema
    if not relative or not _safe_relative_path(relative):
        # 空 = 未声明；非法路径由清单路径检查统一报 XADM-PKG-105
        return []
    try:
        schema = load_package_settings_schema(manifest)
    except SettingsSchemaError as exc:
        return [_problem(exc.code, str(exc), package=manifest.id)]
    known = _known_config_keys(manifest)
    declared_modules = {module.id for module in manifest.modules}
    problems: list[Problem] = []
    for entry in schema.entries:
        if entry.module and entry.module not in declared_modules:
            problems.append(
                _problem(
                    "XADM-PKG-102",
                    f"配置 Schema 条目 {entry.key} 引用了未声明的模块 {entry.module}",
                    package=manifest.id,
                    module=entry.module,
                )
            )
        if _LEGACY_KEY_PATTERN.match(entry.key) and entry.key not in known:
            problems.append(
                _problem(
                    "XADM-PKG-102",
                    f"配置 Schema 条目 {entry.key} 未在包配置键声明中登记"
                    "（seeds/manifest.json config_keys 或内核 settings 契约）",
                    package=manifest.id,
                )
            )
    return problems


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
    if entry.enum and not _enum_contains(entry.enum, normalized):
        raise SettingValueError(f"配置 {entry.key} 的值 {value!r} 不在枚举 {list(entry.enum)} 内")
    return normalized


def mask_setting_value(entry: SettingSchemaEntry, value: Any) -> Any:
    """密钥条目的出口掩码（复用凭据治理的 MASK / 声明键掩码口径）。"""
    if not entry.secret:
        return value
    from common.core.auth.credentials import MASK, is_sensitive_key, mask_sensitive_config_value

    if is_sensitive_key(entry.key):
        return mask_sensitive_config_value(entry.key, value)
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
    """按 Schema 读取配置键的 typed 值（复用 ``SysConfig`` 缓存链）。"""
    entry = schema.get(key)
    if entry is None:
        raise KeyError(f"配置键 {key} 未在配置 Schema 中声明")
    default = copy.deepcopy(entry.default) if entry.has_default else None
    if config is None:
        from common.core.config import SysConfig

        source: Any = SysConfig
    else:
        source = config
    raw = source.get_value(key, default)
    if raw is None:
        raw = default
    try:
        value = validate_setting_value(entry, raw)
    except SettingValueError:
        if strict:
            raise
        logger.warning("setting %s value does not match settings schema type %s; fallback to default", key, entry.type)
        value = _fallback_default(entry)
    if mask_secret:
        return mask_setting_value(entry, value)
    return value
