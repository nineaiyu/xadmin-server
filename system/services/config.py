#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SystemConfig 写入服务：typed 设置页复用既有校验 / 加密 / 缓存失效。"""

import copy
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
from common.utils import get_logger
from system.models import SystemConfig

logger = get_logger(__name__)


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
    return {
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


def list_package_settings_views() -> list[dict[str, Any]]:
    """声明配置 Schema 的包清单：包摘要 + 条目元数据 + 当前生效值。

    包按 ID 排序保证响应稳定；Schema 文件损坏时该包保留摘要并携带
    ``schema_error``（不阻断其余包，也不 500）。
    """
    packages: list[dict[str, Any]] = []
    for record in sorted(discover_package_records(), key=lambda item: item.manifest.id):
        manifest = record.manifest
        relative = manifest.backend.settings_schema
        if not relative:
            continue
        item: dict[str, Any] = {
            "package_id": manifest.id,
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "kind": manifest.kind,
            "path": relative,
            "registered": record.registered,
            "entries": [],
            "schema_error": None,
        }
        try:
            schema = load_package_settings_schema(manifest)
        except SettingsSchemaError as exc:
            item["schema_error"] = {"code": exc.code, "message": str(exc)}
            packages.append(item)
            continue
        item["entries"] = [_package_entry_view(schema, entry) for entry in schema.entries]
        packages.append(item)
    return packages
