#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""v2 清单定位辅助：按 app label / package id / entry point 定位 ``xadmin.json``。"""

from __future__ import annotations

import os
from importlib.util import find_spec
from pathlib import Path

from .manifest import MANIFEST_FILENAME, PACKAGE_ENTRY_POINT_GROUP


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
