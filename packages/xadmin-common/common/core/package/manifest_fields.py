#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包清单字段定义、常量与解析辅助（``manifest.py`` 按域拆分）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from common.settings_contract import kernel_setting

from .models import PackageManifestError

#: 清单文件名
MANIFEST_FILENAME = "xadmin.json"
#: 当前支持的清单 schemaVersion
MANIFEST_SCHEMA_VERSION = 2
#: entry points group：包分发方声明清单提供方
PACKAGE_ENTRY_POINT_GROUP = "xadmin.packages"

#: 字段格式正则（解析期与校验期共用）
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
MODULE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
APP_LABEL_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
CONTRACT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
CONTRACT_VERSION_PATTERN = re.compile(r"^[0-9]+(\.[0-9]+)*$")
FRONTEND_SEMVER_CHARS = re.compile(r"^[~^<>=*0-9.x|, \-]+$")
#: 可选前端 npm 包名（``@scope/name`` 或 ``name``，小写；字段缺省即不声明）
FRONTEND_PACKAGE_PATTERN = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")

KINDS = frozenset({"official", "third-party"})
MODULE_LEVELS = frozenset({"core", "standard", "optional"})
FRONTEND_MODES = frozenset({"bundled", "runtime"})
DATA_RETENTIONS = frozenset({"keep-on-disable", "purge-on-remove"})
#: 官方装配语义枚举（非官方/legacy 清单保持 manual）：
#: - core：默认装入 INSTALLED_APPS 核心段，不可摘除；
#: - optional：默认装入核心段（与 core 同段同序），可经 PACKAGE_DISABLE 摘除（仅限 kind=official）；
#: - xadmin-apps：仅经 XADMIN_APPS 接入；demo-seed：随 demo / DEBUG 条件装配；
#: - manual：不参与装配
ASSEMBLIES = frozenset({"core", "optional", "xadmin-apps", "demo-seed", "manual"})
#: 官方 AppConfig 路径形态：<app>.apps.<Class>
APP_CONFIG_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\.apps\.[A-Za-z_][A-Za-z0-9_]*$")

TOP_LEVEL_KEYS = frozenset(
    {
        "$schema",
        "schemaVersion",
        "id",
        "name",
        "version",
        "kind",
        "description",
        "authors",
        "license",
        "homepage",
        "repository",
        "tags",
        "icon",
        "host",
        "sdk",
        "requires",
        "contracts",
        "modules",
        "backend",
        "frontend",
        "seeds",
        "data",
        "permissions",
        "sandbox",
        "runtime",
    }
)
SDK_KEYS = frozenset({"backend", "frontend"})
CONTRACTS_KEYS = frozenset({"provides", "requires"})
CONTRACT_REF_KEYS = frozenset({"name", "version"})
MODULE_KEYS = frozenset(
    {
        "id",
        "name",
        "labelKey",
        "level",
        "depends",
        "routes",
        "ws",
        "tasks",
        "menus",
        "permissions",
        "owner",
        "note",
        "frontend",
        "impactTables",
    }
)
BACKEND_KEYS = frozenset({"apps", "settingsSchema", "appConfigs", "assembly", "order"})
FRONTEND_KEYS = frozenset({"package", "mode", "i18n", "contributions", "extensions"})
DATA_KEYS = frozenset({"retention", "purge"})


def host_version() -> str:
    """宿主版本号（``settings.VERSION``，事实源 ``server/const.py``；未提供 = 空串）。"""

    return str(kernel_setting("VERSION") or "").strip()


def reject_unknown(data: dict[str, Any], allowed: frozenset[str], context: str, path: Path) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise PackageManifestError(f"{path} 的 {context} 包含未知字段：{'、'.join(unknown)}", "XADM-PKG-102")


def required_text(data: dict[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PackageManifestError(f"{path} 缺少必填字段 {key}（非空字符串）", "XADM-PKG-102")
    return value.strip()


def optional_text(data: dict[str, Any], key: str, path: Path, default: str = "") -> str:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise PackageManifestError(f"{path} 的 {key} 必须是字符串", "XADM-PKG-102")
    return value.strip()


def optional_object(data: dict[str, Any], key: str, path: Path) -> dict[str, Any]:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise PackageManifestError(f"{path} 的 {key} 必须是 JSON 对象", "XADM-PKG-102")
    return value


def string_list(data: dict[str, Any], key: str, path: Path) -> tuple[str, ...]:
    value = data.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise PackageManifestError(f"{path} 的 {key} 必须是字符串数组", "XADM-PKG-102")
    return tuple(item.strip() for item in value)


def backend_rule_problems(
    *,
    apps: tuple[str, ...],
    app_configs: tuple[str, ...],
    assembly: str,
    order: Any,
) -> list[tuple[str, str]]:
    """backend 声明规则单一事实源（解析期与校验期共用）：返回 (问题码, 消息) 列表。"""

    problems: list[tuple[str, str]] = []
    if assembly not in ASSEMBLIES:
        choices = " / ".join(sorted(ASSEMBLIES))
        problems.append(("XADM-PKG-102", f"backend.assembly {assembly!r} 不合法：仅支持 {choices}"))
    if isinstance(order, bool) or not isinstance(order, int) or order < 0:
        problems.append(("XADM-PKG-102", f"backend.order {order!r} 不合法：必须是非负整数"))
    for app_config in app_configs:
        if not isinstance(app_config, str) or not APP_CONFIG_PATTERN.match(app_config):
            problems.append(
                ("XADM-PKG-103", f"backend.appConfigs 中的 {app_config!r} 不合法：须形如 <app>.apps.<Class>")
            )
    if assembly != "manual" and len(app_configs) != len(apps):
        problems.append(
            (
                "XADM-PKG-103",
                f"backend.appConfigs 数量（{len(app_configs)}）与 backend.apps 数量（{len(apps)}）不一致",
            )
        )
    return problems
