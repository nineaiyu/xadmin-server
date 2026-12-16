#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""已卸载插件（墓碑）的 purge 运行期适配：清单还原 + 临时模型注册。

``xadmin package remove`` 后插件不再处于注册态，但其表与数据仍保留。墓碑目录（见
``common.core.package.removed``）保留了包源码/清单，本模块在 purge 进程内临时把插件
源码路径接回 ``sys.path`` 并注册其 ``AppConfig``，使统计 / ``dumpdata`` 备份 / ORM 删除
与已安装包走同一语义；命令结束（含异常）后完整还原注册表与导入路径。
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from django.apps import AppConfig
from django.apps import apps as django_apps

from common.core.package import PackageManifestError, PackageRecord, load_package_manifest
from common.core.package.removed import RemovedPackage, find_removed_package
from common.utils import get_logger

logger = get_logger(__name__)


def resolve_removed_record(identifier: str) -> tuple[PackageRecord | None, RemovedPackage | None]:
    """按 package id / app label 从墓碑还原包记录（未命中或清单损坏返回 ``(None, None)``）。"""

    tombstone = find_removed_package(identifier)
    if tombstone is None:
        return None, None
    try:
        manifest = load_package_manifest(tombstone.manifest_path)
    except PackageManifestError as exc:
        logger.warning("已卸载插件墓碑清单加载失败（package=%s）：%s", tombstone.package_id, exc)
        return None, None
    code_root = tombstone.code_root if tombstone.code_root.is_dir() else manifest.root
    manifest = replace(manifest, root=Path(str(code_root)))
    record = PackageRecord(
        manifest=manifest,
        source="removed-tombstone",
        entry=tombstone.package_id,
        manifest_path=str(tombstone.manifest_path),
        registered=False,
    )
    return record, tombstone


def _config_entry(manifest: Any, label: str) -> str:
    for entry in manifest.backend.app_configs:
        text = str(entry)
        if text.split(".", 1)[0] == label:
            return text
    return label


def _import_candidates(code_root: Path) -> list[str]:
    paths: list[str] = []
    for candidate in (str(code_root.parent), str(code_root)):
        if candidate not in paths:
            paths.append(candidate)
    return paths


def _register_app(manifest: Any, label: str, imported: set[str]) -> str | None:
    before = set(sys.modules)
    added_label = ""
    try:
        config = AppConfig.create(_config_entry(manifest, label))
        config_label = str(config.label)
        if config_label in django_apps.app_configs:
            return None
        django_apps.app_configs[config_label] = config
        added_label = config_label
        config.apps = django_apps
        config.import_models()
    except (ImportError, AttributeError, ValueError, TypeError, LookupError) as exc:
        logger.warning("已卸载插件模型注册失败（label=%s）：%s", label, exc)
        if added_label:
            django_apps.app_configs.pop(added_label, None)
            django_apps.all_models.pop(added_label, None)
            django_apps.clear_cache()
        for name in set(sys.modules) - before:
            sys.modules.pop(name, None)
        return None
    for name in set(sys.modules) - before:
        if name == config_label or name.startswith(f"{config_label}."):
            imported.add(name)
    return config_label


@contextmanager
def activate_removed_models(
    record: PackageRecord | None,
    tombstone: RemovedPackage | None,
) -> Iterator[None]:
    """临时激活墓碑插件模型；已注册或源码不可用时降级为空操作。"""

    if record is None or tombstone is None:
        yield
        return
    manifest = record.manifest
    labels = [str(app).split(".", 1)[0] for app in manifest.backend.apps if str(app).strip()]
    missing = [label for label in labels if label and label not in django_apps.app_configs]
    code_root = Path(str(manifest.root))
    if not missing or not code_root.is_dir():
        yield
        return
    added_paths: list[str] = []
    for candidate in _import_candidates(code_root):
        if candidate not in sys.path:
            sys.path.insert(0, candidate)
            added_paths.append(candidate)
    registered: list[str] = []
    imported: set[str] = set()
    try:
        for label in missing:
            registered_label = _register_app(manifest, label, imported)
            if registered_label is not None:
                registered.append(registered_label)
        if registered:
            django_apps.clear_cache()
        yield
    finally:
        for label in reversed(registered):
            django_apps.app_configs.pop(label, None)
            django_apps.all_models.pop(label, None)
        if registered:
            django_apps.clear_cache()
        for name in imported:
            sys.modules.pop(name, None)
        for path in added_paths:
            if path in sys.path:
                sys.path.remove(path)
