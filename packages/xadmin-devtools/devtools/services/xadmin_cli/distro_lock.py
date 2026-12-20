#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Distro 锁（``xadmin.lock``）的构造、序列化、结构校验与差异对比（纯函数）。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from typing import Any

from common.core.modules import PRESETS
from common.core.package import PackageManifest, PackageRecord, manifest_to_dict

LOCK_SCHEMA_VERSION = 1
LOCK_FILENAME = "xadmin.lock"
_SPLIT_PATTERN = re.compile(r"[,\s]+")


def parse_override_list(value: Any) -> list[str]:
    """把 ``--enable/--disable`` 的逗号/空白分隔输入归一为排序去重列表。"""

    if value is None:
        return []
    if isinstance(value, str):
        parts = _SPLIT_PATTERN.split(value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        parts = []
        for item in value:
            if item is None:
                continue
            parts.extend(_SPLIT_PATTERN.split(str(item)))
    else:
        parts = _SPLIT_PATTERN.split(str(value))
    return sorted({part for part in parts if part})


def canonical_manifest_checksum(manifest: PackageManifest) -> str:
    """对 ``manifest_to_dict`` 做规范 JSON 序列化后的 sha256 十六进制指纹。"""

    text = json.dumps(
        manifest_to_dict(manifest),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def select_official_packages(
    records: Sequence[PackageRecord],
    enabled_modules: Iterable[str],
    disabled_packages: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """选出启用的官方包并按 id 升序：``kind==official``、未摘除 且（无模块 或 与启用集合有交集）。"""

    enabled = {str(item) for item in enabled_modules}
    disabled = {str(item) for item in disabled_packages}
    selected: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if manifest.kind != "official" or manifest.id in disabled:
            continue
        module_ids = sorted(str(module.id) for module in manifest.modules)
        if module_ids and not (set(module_ids) & enabled):
            continue
        selected.append(
            {
                "id": manifest.id,
                "version": manifest.version,
                "kind": manifest.kind,
                "checksum": canonical_manifest_checksum(manifest),
                "modules": module_ids,
            }
        )
    selected.sort(key=lambda entry: str(entry["id"]))
    return selected


def build_lock_dto(
    *,
    preset: str,
    host_version: str,
    sdk_backend: str,
    enabled: Iterable[str],
    disabled: Iterable[str],
    enable_overrides: Iterable[str],
    disable_overrides: Iterable[str],
    packages: list[dict[str, Any]],
    package_disable: Iterable[str] = (),
) -> dict[str, Any]:
    """构造 schemaVersion 1 的锁 DTO（集合统一排序，便于复现）。"""

    return {
        "schemaVersion": LOCK_SCHEMA_VERSION,
        "preset": preset,
        "hostVersion": host_version,
        "sdk": {"backend": sdk_backend},
        "overrides": {
            "enable": sorted({str(item) for item in enable_overrides}),
            "disable": sorted({str(item) for item in disable_overrides}),
        },
        "modules": {
            "enabled": sorted(str(item) for item in enabled),
            "disabled": sorted(str(item) for item in disabled),
        },
        "packageDisable": sorted({str(item) for item in package_disable}),
        "packages": packages,
    }


def lock_to_text(lock: dict[str, Any]) -> str:
    """锁文件写出文本：缩进 2、键排序、UTF-8 非转义与尾随换行。"""

    return json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _validate_package_entry(index: int, entry: Any) -> list[str]:
    if not isinstance(entry, dict):
        return [f"packages[{index}] 必须是 JSON 对象"]
    errors: list[str] = []
    for key in ("id", "version", "kind", "checksum"):
        value = entry.get(key)
        if not isinstance(value, str) or not value:
            errors.append(f"packages[{index}].{key} 必须是非空字符串")
    if not _is_str_list(entry.get("modules")):
        errors.append(f"packages[{index}].modules 必须是字符串数组")
    return errors


def validate_lock_payload(data: Any) -> list[str]:
    """校验锁文件必填字段与类型，返回可读问题列表（空列表 = 合法）。"""

    if not isinstance(data, dict):
        return ["锁文件顶层必须是 JSON 对象"]
    errors: list[str] = []
    schema = data.get("schemaVersion")
    if not isinstance(schema, int) or isinstance(schema, bool):
        errors.append("缺少整数字段 schemaVersion")
    elif schema != LOCK_SCHEMA_VERSION:
        errors.append(f"schemaVersion={schema} 不受支持（仅支持 {LOCK_SCHEMA_VERSION}）")
    preset = data.get("preset")
    if not isinstance(preset, str) or preset not in PRESETS:
        errors.append(f"preset 不合法（可选：{'/'.join(PRESETS)}）")
    if not isinstance(data.get("hostVersion"), str):
        errors.append("缺少字符串字段 hostVersion")
    sdk = data.get("sdk")
    if not isinstance(sdk, dict) or not isinstance(sdk.get("backend"), str):
        errors.append("缺少字符串字段 sdk.backend")
    overrides = data.get("overrides")
    if (
        not isinstance(overrides, dict)
        or not _is_str_list(overrides.get("enable"))
        or not _is_str_list(overrides.get("disable"))
    ):
        errors.append("overrides.enable/disable 必须是字符串数组")
    modules = data.get("modules")
    if (
        not isinstance(modules, dict)
        or not _is_str_list(modules.get("enabled"))
        or not _is_str_list(modules.get("disabled"))
    ):
        errors.append("modules.enabled/disabled 必须是字符串数组")
    package_disable = data.get("packageDisable")
    if package_disable is not None and not _is_str_list(package_disable):
        errors.append("packageDisable 必须是字符串数组")
    packages = data.get("packages")
    if not isinstance(packages, list):
        errors.append("缺少数组字段 packages")
    else:
        for index, entry in enumerate(packages):
            errors.extend(_validate_package_entry(index, entry))
    return errors


def _module_drift(locked: dict[str, Any], expected: dict[str, Any], key: str, label: str) -> str | None:
    locked_modules = locked.get("modules") or {}
    expected_modules = expected.get("modules") or {}
    locked_set = set(locked_modules.get(key) or [])
    expected_set = set(expected_modules.get(key) or [])
    if locked_set == expected_set:
        return None
    parts: list[str] = []
    missing = sorted(expected_set - locked_set)
    extra = sorted(locked_set - expected_set)
    if missing:
        parts.append(f"缺少 {', '.join(missing)}")
    if extra:
        parts.append(f"多出 {', '.join(extra)}")
    return f"modules.{key}（{label}）不一致：{'；'.join(parts)}"


def _package_drift(locked: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    locked_map = {str(item.get("id")): item for item in locked.get("packages") or [] if isinstance(item, dict)}
    expected_map = {str(item.get("id")): item for item in expected.get("packages") or [] if isinstance(item, dict)}
    drift: list[str] = []
    for package_id in sorted(set(expected_map) - set(locked_map)):
        entry = expected_map[package_id]
        drift.append(f"包集合不一致：锁内缺少官方包 {package_id}（{entry.get('version')}）")
    for package_id in sorted(set(locked_map) - set(expected_map)):
        entry = locked_map[package_id]
        drift.append(f"包集合不一致：锁内多出非当前官方包 {package_id}（{entry.get('version')}）")
    for package_id in sorted(set(locked_map) & set(expected_map)):
        locked_entry = locked_map[package_id]
        expected_entry = expected_map[package_id]
        if locked_entry.get("version") != expected_entry.get("version"):
            drift.append(
                f"包 {package_id} 版本不一致：锁内 {locked_entry.get('version')}，当前 {expected_entry.get('version')}"
            )
        if locked_entry.get("checksum") != expected_entry.get("checksum"):
            drift.append(
                f"包 {package_id} 清单指纹不一致：锁内 {locked_entry.get('checksum')}，当前 {expected_entry.get('checksum')}"
            )
        locked_modules = sorted(str(item) for item in locked_entry.get("modules") or [])
        expected_modules = sorted(str(item) for item in expected_entry.get("modules") or [])
        if locked_modules != expected_modules:
            drift.append(f"包 {package_id} 模块声明不一致：锁内 {locked_modules}，当前 {expected_modules}")
        if locked_entry.get("kind") != expected_entry.get("kind"):
            drift.append(
                f"包 {package_id} 类型不一致：锁内 {locked_entry.get('kind')}，当前 {expected_entry.get('kind')}"
            )
    return drift


def lock_drift(locked: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """对比锁内记录与按锁内配置重算的计划，返回人类可读差异列表。"""

    drift: list[str] = []
    for key, label in (("enabled", "启用模块"), ("disabled", "停用模块")):
        message = _module_drift(locked, expected, key, label)
        if message:
            drift.append(message)
    locked_disable = sorted({str(item) for item in locked.get("packageDisable") or []})
    expected_disable = sorted({str(item) for item in expected.get("packageDisable") or []})
    if locked_disable != expected_disable:
        drift.append(f"packageDisable（摘除包）不一致：锁内 {locked_disable}，当前 {expected_disable}")
    drift.extend(_package_drift(locked, expected))
    return drift
