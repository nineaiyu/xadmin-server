#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包注册表：清单发现（已安装 app / entry point / 官方包补全）与注册表级校验入口。"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common.settings_contract import kernel_required_setting
from common.utils import get_logger

from .assembly import OFFICIAL_PACKAGE_IDS, official_manifest_files
from .manifest import (
    MANIFEST_FILENAME,
    PACKAGE_ENTRY_POINT_GROUP,
    PackageManifestError,
    load_package_manifest,
)
from .models import PackageManifest
from .runtime import runtime_requires_restart
from .validation import validate_package_registry as validate_package_registry

logger = get_logger(__name__)


@dataclass(frozen=True)
class Problem:
    """统一问题对象（问题码见接口协议）。"""

    code: str
    message: str
    package: str = ""
    module: str = ""
    path: str = ""


@dataclass(frozen=True)
class PackageRecord:
    """注册表中的一条包记录（清单 + 发现来源 + 注册态）。"""

    manifest: PackageManifest
    source: str
    entry: str
    manifest_path: str = ""
    registered: bool = True


# ---------------------------------------------------------------- 发现


def _config_label(config: Any) -> str:
    label = str(getattr(config, "label", "") or "")
    if label:
        return label
    name = str(getattr(config, "name", "") or "")
    return name.rsplit(".", 1)[-1]


def _config_dir(config: Any) -> Path | None:
    value = getattr(config, "path", None)
    return Path(str(value)) if value else None


def _is_registered(manifest: PackageManifest, installed_labels: set[str]) -> bool:
    return all(app in installed_labels for app in manifest.backend.apps)


def _try_load(path: Path) -> PackageManifest | None:
    try:
        return load_package_manifest(path)
    except PackageManifestError as exc:
        logger.warning("包清单 %s 加载失败，已跳过：%s", path, exc)
        return None


def _warn_legacy_v1_manifest(directory: Path) -> None:
    from .startup import legacy_v1_manifest_notice

    notice = legacy_v1_manifest_notice(directory)
    if notice is not None:
        extra = {key: value for key, value in notice.items() if key != "message"}
        logger.warning(notice["message"], extra=extra)


def _entry_point_path(entry_point: Any) -> Path | None:
    provider = entry_point.load()
    value = provider() if callable(provider) else provider
    if not isinstance(value, (str, os.PathLike)):
        return None
    candidate = Path(value)
    return candidate if candidate.is_file() else None


def _iter_entry_point_paths() -> Iterator[tuple[str, Path]]:
    from importlib.metadata import entry_points

    for entry_point in entry_points(group=PACKAGE_ENTRY_POINT_GROUP):
        name = str(getattr(entry_point, "name", "") or "")
        try:
            path = _entry_point_path(entry_point)
        except (ImportError, AttributeError, TypeError, OSError, ValueError) as exc:
            logger.warning("包入口点 %s（%s）加载失败，已跳过：%s", name or entry_point, PACKAGE_ENTRY_POINT_GROUP, exc)
            continue
        if path is not None:
            yield name, path


def _record(
    manifest: PackageManifest,
    source: str,
    entry: str,
    manifest_path: str,
    installed_labels: set[str],
) -> PackageRecord:
    return PackageRecord(
        manifest=manifest,
        source=source,
        entry=entry,
        manifest_path=manifest_path,
        registered=_is_registered(manifest, installed_labels),
    )


def _discover_installed_v2(
    configs: Sequence[Any],
    installed: set[str],
    records: list[PackageRecord],
    seen_paths: set[Path],
    seen_dirs: set[Path],
    covered_apps: set[str],
) -> None:
    for config in configs:
        directory = _config_dir(config)
        if directory is None:
            continue
        manifest_file = directory / MANIFEST_FILENAME
        if not manifest_file.is_file():
            _warn_legacy_v1_manifest(directory)
            continue
        resolved = manifest_file.resolve()
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        seen_dirs.add(resolved.parent)
        manifest = _try_load(manifest_file)
        if manifest is None:
            continue
        records.append(_record(manifest, "xadmin.json", _config_label(config), str(manifest_file), installed))
        covered_apps.update(manifest.backend.apps)


def _discover_entry_point_v2(
    installed: set[str],
    records: list[PackageRecord],
    seen_paths: set[Path],
    seen_dirs: set[Path],
    covered_apps: set[str],
) -> None:
    for name, path in _iter_entry_point_paths():
        resolved = path.resolve()
        if resolved in seen_paths:
            continue
        if path.name == "plugin.json":
            _warn_legacy_v1_manifest(path.parent)
            continue
        seen_paths.add(resolved)
        seen_dirs.add(resolved.parent)
        manifest = _try_load(path)
        if manifest is None:
            continue
        records.append(_record(manifest, "xadmin.json", name, str(path), installed))
        covered_apps.update(manifest.backend.apps)


def _discover_official_packages(
    installed: set[str],
    records: list[PackageRecord],
    seen_paths: set[Path],
    seen_dirs: set[Path],
    covered_apps: set[str],
) -> None:
    """补全官方包清单（根目录与 ``packages/*/*`` 工作区成员；未装配的 registered=False）。"""

    project_dir = Path(str(kernel_required_setting("PROJECT_DIR")))
    for path in official_manifest_files(project_dir):
        resolved = path.resolve()
        if resolved in seen_paths or resolved.parent in seen_dirs:
            continue
        manifest = _try_load(path)
        if manifest is None:
            continue
        if manifest.id not in OFFICIAL_PACKAGE_IDS:
            continue
        app_labels = set(manifest.backend.apps)
        if manifest.id in covered_apps or app_labels & covered_apps:
            continue
        seen_paths.add(resolved)
        seen_dirs.add(resolved.parent)
        covered_apps.add(manifest.id)
        covered_apps.update(app_labels)
        records.append(_record(manifest, "xadmin.json", manifest.id, str(path), installed))


def discover_package_records() -> list[PackageRecord]:
    """发现全部可发现的包记录：v2 ``xadmin.json`` 清单（已安装 app / entry point / 官方包补全）。"""

    from django.apps import apps as django_apps

    configs = list(django_apps.get_app_configs())
    installed = {_config_label(config) for config in configs if _config_label(config)}
    records: list[PackageRecord] = []
    seen_paths: set[Path] = set()
    seen_dirs: set[Path] = set()
    covered_apps: set[str] = set()
    _discover_installed_v2(configs, installed, records, seen_paths, seen_dirs, covered_apps)
    _discover_entry_point_v2(installed, records, seen_paths, seen_dirs, covered_apps)
    _discover_official_packages(installed, records, seen_paths, seen_dirs, covered_apps)
    return records


# ---------------------------------------------------------------- CLI 归一


def package_dict(record: PackageRecord) -> dict[str, Any]:
    """PackageRecord → CLI JSON DTO（字段见数据结构文档 §4）。"""

    manifest = record.manifest
    return {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "kind": manifest.kind,
        "description": manifest.description,
        "host": manifest.host,
        "sdk": {"backend": manifest.sdk_backend, "frontend": manifest.sdk_frontend},
        "apps": list(manifest.backend.apps),
        "modules": [
            {
                "id": module.id,
                "name": module.name,
                "level": module.level,
                "depends": list(module.depends),
                "owner": module.owner,
                "frontend": {
                    "views": list(module.frontend.views),
                    "api": list(module.frontend.api),
                    "i18n": list(module.frontend.i18n),
                },
            }
            for module in manifest.modules
        ],
        "frontend": {
            "mode": manifest.frontend.mode,
            "package": manifest.frontend.package,
            "extensions": manifest.frontend.extensions,
            "i18n": manifest.frontend.i18n,
            "contributions": manifest.frontend.contributions,
        },
        "runtime": {
            "capabilities": list(manifest.runtime.capabilities),
            "requiresRestart": runtime_requires_restart(manifest),
        },
        "source": record.source,
        "entry": record.entry,
        "manifest_path": record.manifest_path,
        "registered": record.registered,
    }
