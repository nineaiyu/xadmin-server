#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包配置 Schema 的注册表级只读视图与键命名映射诊断（不访问数据库）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .settings_schema import (
    PackageSettingsSchema,
    SettingSchemaEntry,
    SettingsSchemaError,
    known_package_config_keys,
    load_package_settings_schema,
    package_settings_schema_summary,
)

if TYPE_CHECKING:
    from .registry import PackageRecord


def _discover(records: Sequence[PackageRecord] | None) -> list[PackageRecord]:
    if records is not None:
        return sorted(records, key=lambda item: item.manifest.id)
    from .registry import discover_package_records

    return sorted(discover_package_records(), key=lambda item: item.manifest.id)


def list_package_settings_schemas(
    records: Sequence[PackageRecord] | None = None,
    *,
    include_without_schema: bool = False,
) -> list[dict[str, Any]]:
    """列出全部可发现包的只读配置 Schema 摘要（供后台按 Schema 渲染 / CLI 消费）。"""
    items: list[dict[str, Any]] = []
    for record in _discover(records):
        manifest = record.manifest
        relative = manifest.backend.settings_schema
        if not relative and not include_without_schema:
            continue
        item: dict[str, Any] = {
            "package_id": manifest.id,
            "name": manifest.name,
            "kind": manifest.kind,
            "source": record.source,
            "registered": record.registered,
            "settings_schema": None,
        }
        if relative:
            try:
                item["settings_schema"] = package_settings_schema_summary(manifest)
            except SettingsSchemaError as exc:
                item["settings_schema"] = {
                    "path": relative,
                    "error": {"code": exc.code, "message": str(exc)},
                }
        items.append(item)
    return items


def find_package_settings_schema(
    package_id: str,
    records: Sequence[PackageRecord] | None = None,
) -> PackageSettingsSchema | None:
    """按包 ID 加载完整配置 Schema；未知包 / 未声明 Schema 返回 ``None``。

    Schema 文件损坏时抛 :class:`SettingsSchemaError`（由调用方转成业务错误）。
    """
    target = str(package_id or "").strip()
    if not target:
        return None
    for record in _discover(records):
        manifest = record.manifest
        if manifest.id != target:
            continue
        if not manifest.backend.settings_schema:
            return None
        return load_package_settings_schema(manifest)
    return None


def _conflict(code: str, package: str, key: str, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "package": package, "key": key, "message": message}
    payload.update(extra)
    return payload


def _entry_view(entry: SettingSchemaEntry) -> dict[str, Any]:
    view: dict[str, Any] = {
        "key": entry.key,
        "storageKey": entry.storage_key,
        "type": entry.type,
        "secret": entry.secret,
        "requiresRestart": entry.requires_restart,
        "module": entry.module,
        "configKey": entry.config_key or None,
        "dottedKey": entry.dotted_key or None,
    }
    for name, value in (
        ("items", entry.items.to_dict() if entry.items is not None else None),
        ("properties", {key: node.to_dict() for key, node in entry.properties} or None),
        ("minimum", entry.minimum),
        ("maximum", entry.maximum),
        ("minLength", entry.min_length),
        ("maxLength", entry.max_length),
        ("pattern", entry.pattern or None),
    ):
        if value is not None:
            view[name] = value
    return view


def _diagnose_schema(
    manifest: Any,
    schema: PackageSettingsSchema,
    storage_owners: dict[str, str],
    alias_owners: dict[str, str],
    conflicts: list[dict[str, Any]],
) -> dict[str, Any]:
    package_id = manifest.id
    known = known_package_config_keys(manifest)
    aliased_storage = {entry.storage_key for entry in schema.entries if entry.is_dotted_key and entry.config_key}
    package: dict[str, Any] = {
        "package_id": package_id,
        "name": manifest.name,
        "path": manifest.backend.settings_schema,
        "entries": [],
        "mappings": [],
        "new_keys": [],
        "legacy_without_alias": [],
    }
    for entry in schema.entries:
        package["entries"].append(_entry_view(entry))
        owner = storage_owners.setdefault(entry.storage_key, package_id)
        if owner != package_id:
            conflicts.append(
                _conflict(
                    "SETTINGS_KEY_MAPPING_CONFLICT",
                    package_id,
                    entry.key,
                    f"存储键 {entry.storage_key} 同时被 {owner} 与 {package_id} 使用",
                    storageKey=entry.storage_key,
                )
            )
        if entry.is_dotted_key:
            alias_owner = alias_owners.setdefault(entry.key, package_id)
            if alias_owner != package_id:
                conflicts.append(
                    _conflict(
                        "SETTINGS_KEY_MAPPING_CONFLICT",
                        package_id,
                        entry.key,
                        f"点分键 {entry.key} 同时被 {alias_owner} 与 {package_id} 使用",
                        alias=entry.key,
                    )
                )
            if entry.config_key:
                package["mappings"].append(
                    {"key": entry.key, "configKey": entry.config_key, "storageKey": entry.storage_key}
                )
                if entry.config_key not in known:
                    conflicts.append(
                        _conflict(
                            "SETTINGS_LEGACY_ALIAS_UNKNOWN",
                            package_id,
                            entry.key,
                            f"新键 {entry.key} 的 configKey {entry.config_key} 未在包 config_keys 或内核 settings 契约中登记",
                            configKey=entry.config_key,
                        )
                    )
            else:
                package["new_keys"].append({"key": entry.key, "storageKey": entry.storage_key})
            continue
        if entry.dotted_key:
            alias_owner = alias_owners.setdefault(entry.dotted_key, package_id)
            if alias_owner != package_id:
                conflicts.append(
                    _conflict(
                        "SETTINGS_KEY_MAPPING_CONFLICT",
                        package_id,
                        entry.key,
                        f"点分别名 {entry.dotted_key} 同时被 {alias_owner} 与 {package_id} 使用",
                        alias=entry.dotted_key,
                    )
                )
            package["mappings"].append(
                {"key": entry.dotted_key, "configKey": entry.key, "storageKey": entry.storage_key}
            )
            continue
        if entry.storage_key not in aliased_storage:
            package["legacy_without_alias"].append(entry.key)
    return package


def diagnose_setting_key_mappings(
    records: Sequence[PackageRecord] | None = None,
) -> dict[str, Any]:
    """只读诊断配置键命名映射（新键 ``<package>.<module>.<key>`` ↔ 存量扁平键）。

    ``configKey`` 指向的存量别名必须已在包 ``config_keys`` / 内核 settings 契约登记；
    同一存储键不得跨条目或跨包复用。未登记 ``configKey`` 的点分键视为新增键；
    存量扁平键若暂无点分别名会列入 ``legacy_without_alias``（仅供迁移规划，不阻断）。
    """
    packages: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    storage_owners: dict[str, str] = {}
    alias_owners: dict[str, str] = {}
    for record in _discover(records):
        manifest = record.manifest
        relative = manifest.backend.settings_schema
        if not relative:
            continue
        try:
            schema = load_package_settings_schema(manifest)
        except SettingsSchemaError as exc:
            conflicts.append(_conflict("SETTINGS_SCHEMA_ERROR", manifest.id, "", str(exc), path=relative))
            packages.append(
                {
                    "package_id": manifest.id,
                    "name": manifest.name,
                    "path": relative,
                    "schema_error": {"code": exc.code, "message": str(exc)},
                    "entries": [],
                    "mappings": [],
                    "new_keys": [],
                    "legacy_without_alias": [],
                }
            )
            continue
        packages.append(_diagnose_schema(manifest, schema, storage_owners, alias_owners, conflicts))
    mappings = [
        {"package": package["package_id"], **mapping} for package in packages for mapping in package["mappings"]
    ]
    new_keys = [{"package": package["package_id"], **item} for package in packages for item in package["new_keys"]]
    legacy_without_alias = [
        {"package": package["package_id"], "key": key}
        for package in packages
        for key in package["legacy_without_alias"]
    ]
    return {
        "ok": not conflicts,
        "packages": packages,
        "mappings": mappings,
        "new_keys": new_keys,
        "legacy_without_alias": legacy_without_alias,
        "conflicts": conflicts,
    }
