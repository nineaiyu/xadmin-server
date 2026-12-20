#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SystemConfig 写入服务：typed 设置页复用既有校验 / 加密 / 缓存失效。"""

import copy
import time
from pathlib import Path
from typing import Any

from common.core.config import SysConfig, UserConfig
from common.core.package import (
    PackageSettingsSchema,
    SettingSchemaEntry,
    SettingsSchemaError,
    discover_package_records,
    get_package_setting,
    load_package_settings_schema,
    mask_setting_value,
    validate_setting_value,
)
from common.settings_contract import kernel_required_setting
from common.utils import get_logger
from system.models import SystemConfig

logger = get_logger(__name__)

#: 插件配置视图元数据缓存 TTL（秒）：短 TTL + 根目录 mtime 失效，不新增 Django cache 键
PACKAGE_SETTINGS_VIEWS_TTL_SECONDS = 30.0
_VIEWS_CACHE: dict[str, tuple[float, tuple[float, ...], list[dict[str, Any]]]] = {}


def save_system_config_value(
    key: str,
    value: Any,
    *,
    user: Any = None,
    request: Any = None,
) -> SystemConfig:
    """按 SystemConfig 的既有序列化器写入一个配置键。

    - 类型校验 / 敏感字段加密 / 缓存失效与系统配置页同源；
    - 行不存在时创建并记录 creator；存在时保留原 creator；
    - 写后强制 is_active=True（typed 设置页保存即启用，避免「保存了但没生效」）。
    """
    from system.serializers.config import SystemConfigSerializer

    row = SystemConfig.objects.filter(key=key).first()
    serializer = SystemConfigSerializer(
        row,
        data={"key": key, "value": value},
        partial=row is not None,
        context={"request": request},
    )
    serializer.is_valid(raise_exception=True)
    obj: SystemConfig = serializer.save(**({"creator": user} if row is None else {}))
    if not obj.is_active:
        obj.is_active = True
        obj.save(update_fields=["is_active", "updated_time"])
    SysConfig.invalid_config_cache(key=key)
    UserConfig("*").invalid_config_cache(key=key)
    logger.info("system config saved. key:%s user:%s", key, getattr(user, "pk", None))
    return obj


def read_package_setting(
    schema: PackageSettingsSchema,
    key: str,
    *,
    mask_secret: bool = False,
    strict: bool = False,
) -> Any:
    """按包配置 Schema 读取 typed 值（Schema 键或存量别名均可，复用 SysConfig 缓存链）。"""
    return get_package_setting(schema, key, mask_secret=mask_secret, strict=strict)


def save_package_setting(
    schema: PackageSettingsSchema,
    key: str,
    value: Any,
    *,
    user: Any = None,
    request: Any = None,
    mask_secret: bool = False,
) -> Any:
    """按包配置 Schema 校验并写入配置键（复用 SystemConfig 序列化器 / 加密 / 缓存失效）。

    点分新键声明 ``configKey`` 时写到对应存量存储键，保证旧读取方与存量行兼容；
    写入前按 Schema 类型与枚举收敛，不接受 Schema 未声明的键。
    """
    entry = schema.get(key)
    if entry is None:
        raise KeyError(f"配置键 {key} 未在配置 Schema 中声明")
    normalized = validate_setting_value(entry, value)
    save_system_config_value(entry.storage_key, normalized, user=user, request=request)
    return mask_setting_value(entry, normalized) if mask_secret else normalized


def _package_entry_view(schema: PackageSettingsSchema, entry: SettingSchemaEntry) -> dict[str, Any]:
    """单个 Schema 条目 + 当前生效值（密钥条目出口掩码，绝不下发明文）。"""
    view: dict[str, Any] = {
        "key": entry.key,
        "storage_key": entry.storage_key,
        "type": entry.type,
        "title": entry.title,
        "description": entry.description,
        "module": entry.module,
        "secret": entry.secret,
        "requires_restart": entry.requires_restart,
        "has_default": entry.has_default,
        "default": copy.deepcopy(entry.default) if entry.has_default else None,
        "enum": [copy.deepcopy(item) for item in entry.enum],
        "value": read_package_setting(schema, entry.key, mask_secret=True),
    }
    for name, value in (
        ("dotted_key", entry.dotted_key or None),
        ("items", entry.items.to_dict() if entry.items is not None else None),
        ("properties", {key: node.to_dict() for key, node in entry.properties} or None),
        ("minimum", entry.minimum),
        ("maximum", entry.maximum),
        ("min_length", entry.min_length),
        ("max_length", entry.max_length),
        ("pattern", entry.pattern or None),
    ):
        if value is not None:
            view[name] = value
    return view


def _project_root() -> Path:
    return Path(str(kernel_required_setting("PROJECT_DIR")))


def _root_mtime_signature(root: Path) -> tuple[float, ...]:
    """根目录与清单 / Schema 文件 mtime 指纹：目录或文件变更即刷新缓存。"""

    mtimes: list[float] = []
    for candidate in (root, root / "packages"):
        try:
            mtimes.append(candidate.stat().st_mtime)
        except OSError:
            continue
    for pattern in (
        "*/xadmin.json",
        "packages/*/*/xadmin.json",
        "*/settings.schema.json",
        "packages/*/*/settings.schema.json",
    ):
        try:
            paths = sorted(root.glob(pattern))
        except OSError:
            continue
        for path in paths:
            try:
                mtimes.append(path.stat().st_mtime)
            except OSError:
                continue
    return tuple(mtimes)


def clear_package_settings_views_cache() -> None:
    """清空插件配置视图元数据进程缓存（测试隔离 / 显式刷新用）。"""

    _VIEWS_CACHE.clear()


def _load_package_settings_descriptors() -> list[dict[str, Any]]:
    descriptors: list[dict[str, Any]] = []
    for record in sorted(discover_package_records(), key=lambda item: item.manifest.id):
        manifest = record.manifest
        relative = manifest.backend.settings_schema
        if not relative:
            continue
        descriptor: dict[str, Any] = {
            "package_id": manifest.id,
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "kind": manifest.kind,
            "path": relative,
            "registered": record.registered,
            "schema": None,
            "schema_error": None,
        }
        try:
            descriptor["schema"] = load_package_settings_schema(manifest)
        except SettingsSchemaError as exc:
            descriptor["schema_error"] = {"code": exc.code, "message": str(exc)}
        descriptors.append(descriptor)
    return descriptors


def _render_package_settings_view(descriptor: dict[str, Any]) -> dict[str, Any]:
    schema: PackageSettingsSchema | None = descriptor["schema"]
    schema_error = descriptor["schema_error"]
    return {
        "package_id": descriptor["package_id"],
        "id": descriptor["id"],
        "name": descriptor["name"],
        "version": descriptor["version"],
        "kind": descriptor["kind"],
        "path": descriptor["path"],
        "registered": descriptor["registered"],
        "entries": [_package_entry_view(schema, entry) for entry in schema.entries] if schema is not None else [],
        "schema_error": copy.deepcopy(schema_error) if schema_error else None,
    }


def list_package_settings_views() -> list[dict[str, Any]]:
    """声明配置 Schema 的包清单：包摘要 + 条目元数据 + 当前生效值。

    包按 ID 排序保证响应稳定；Schema 文件损坏时该包保留摘要并携带
    ``schema_error``（不阻断其余包，也不 500）。发现与 Schema 解析元数据按
    （根目录 + mtime 指纹 + 短 TTL）进程内缓存，当前值每次实时读取。
    """
    root = _project_root()
    now = time.monotonic()
    signature = _root_mtime_signature(root)
    cache_key = str(root)
    cached = _VIEWS_CACHE.get(cache_key)
    if cached is None or now >= cached[0] or cached[1] != signature:
        descriptors = _load_package_settings_descriptors()
        _VIEWS_CACHE[cache_key] = (now + PACKAGE_SETTINGS_VIEWS_TTL_SECONDS, signature, descriptors)
    else:
        descriptors = cached[2]
    return [_render_package_settings_view(descriptor) for descriptor in descriptors]
