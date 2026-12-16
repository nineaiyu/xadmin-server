#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""v2 清单兼容辅助：v2 → v1 视图适配与按 app label / package id 定位清单。"""

from __future__ import annotations

import os
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from common.core.plugin_manifest import MANIFEST_FILENAME as LEGACY_MANIFEST_FILENAME
from common.core.plugin_manifest import (
    PluginManifest,
    plugin_manifest_path,
)

from .manifest import MANIFEST_FILENAME, PACKAGE_ENTRY_POINT_GROUP
from .models import PackageManifest


def v2_to_plugin_manifest(package: PackageManifest) -> PluginManifest:
    """把 v2 ``xadmin.json`` 适配为现有 ``plugin_install`` / ``doctor`` 消费的 v1 视图。"""

    frontend: dict[str, Any] = {}
    if package.frontend.extensions:
        frontend["extensions"] = package.frontend.extensions
    return PluginManifest(
        id=package.id,
        name=package.name,
        version=package.version,
        description=package.description,
        host=package.host,
        apps=tuple(package.backend.apps),
        frontend=frontend,
        contracts=tuple(ref.name for ref in package.contracts.provides),
        modules=tuple(module.id for module in package.modules),
        requires=tuple(package.requires),
        root=package.root,
    )


def _package_dir(app_label: str) -> Path | None:
    """按 app label 定位包目录：已安装 app 优先，其次按模块可导入性探测。"""

    from django.apps import apps as django_apps

    try:
        config = django_apps.get_app_config(app_label)
    except LookupError:
        config = None
    if config is not None:
        return Path(str(config.path))
    try:
        spec = find_spec(app_label)
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    locations = list(spec.submodule_search_locations or ())
    if locations:
        return Path(locations[0])
    return Path(spec.origin).parent if spec.origin else None


def _entry_point_path(app_label: str) -> Path | None:
    from importlib.metadata import entry_points

    for entry_point in entry_points(group=PACKAGE_ENTRY_POINT_GROUP):
        if str(getattr(entry_point, "name", "") or "") != app_label:
            continue
        try:
            provider = entry_point.load()
            value = provider() if callable(provider) else provider
        except (ImportError, AttributeError, TypeError, OSError, ValueError):
            continue
        if not isinstance(value, (str, os.PathLike)):
            continue
        candidate = Path(value)
        if candidate.is_file():
            return candidate
    return None


def _installed_manifest_by_id(package_id: str) -> Path | None:
    from django.apps import apps as django_apps

    from .manifest import PackageManifestError, load_package_manifest

    for config in django_apps.get_app_configs():
        directory = getattr(config, "path", None)
        if not directory:
            continue
        candidate = Path(str(directory)) / MANIFEST_FILENAME
        if not candidate.is_file():
            continue
        try:
            manifest = load_package_manifest(candidate)
        except PackageManifestError:
            continue
        if manifest.id == package_id:
            return candidate
    return None


def v2_manifest_path(identifier: str) -> Path | None:
    """按 app label / package id 定位 v2 ``xadmin.json``（未找到返回 None）。"""

    directory = _package_dir(identifier)
    if directory is not None:
        candidate = directory / MANIFEST_FILENAME
        if candidate.is_file():
            return candidate
    entry = _entry_point_path(identifier)
    if entry is not None:
        return entry
    by_id = _installed_manifest_by_id(identifier)
    if by_id is not None:
        return by_id
    return None


def locate_plugin_manifest(identifier: str) -> Path | None:
    """定位插件清单：v2 ``xadmin.json`` 优先，其次 v1 ``plugin.json``（含入口点回退）。"""

    directory = _package_dir(identifier)
    if directory is not None:
        package = directory / MANIFEST_FILENAME
        if package.is_file():
            return package
        legacy = directory / LEGACY_MANIFEST_FILENAME
        if legacy.is_file():
            return legacy
    return v2_manifest_path(identifier) or plugin_manifest_path(identifier)
