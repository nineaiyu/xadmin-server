#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package remove`` 的清单无关定位：插件 app 不可导入时仍可找到待移除条目。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings

from common.core.package import MANIFEST_FILENAME, PackageManifestError, load_package_manifest
from common.core.package.removed import find_removed_package


@dataclass(frozen=True)
class RemoveSubject:
    """remove 目标：包 id / 版本 / app 列表 + 可选清单归档位置。"""

    package_id: str
    version: str
    apps: tuple[str, ...]
    manifest_path: str | None = None
    code_root: str | None = None


def subject_from_record(record: Any) -> RemoveSubject:
    manifest = record.manifest
    manifest_path = record.manifest_path or str(Path(manifest.root) / MANIFEST_FILENAME)
    return RemoveSubject(
        package_id=manifest.id,
        version=manifest.version,
        apps=tuple(str(app) for app in manifest.backend.apps),
        manifest_path=manifest_path,
        code_root=str(manifest.root),
    )


def _manifest_candidates() -> list[Path]:
    """宿主插件目录下的清单候选（``plugins/<dir>/{xadmin.json,<pkg>/xadmin.json}``）。"""

    root = Path(str(settings.PROJECT_DIR)) / "plugins"
    if not root.is_dir():
        return []
    candidates: list[Path] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name == ".removed":
            continue
        direct = entry / MANIFEST_FILENAME
        if direct.is_file():
            candidates.append(direct)
        candidates.extend(sorted(entry.glob(f"*/{MANIFEST_FILENAME}")))
    return candidates


def _subject_from_manifest(manifest_path: Path, raw_id: str) -> RemoveSubject | None:
    try:
        manifest = load_package_manifest(manifest_path)
    except PackageManifestError:
        return None
    if manifest.id != raw_id and raw_id not in manifest.backend.apps:
        return None
    return RemoveSubject(
        package_id=manifest.id,
        version=manifest.version,
        apps=tuple(str(app) for app in manifest.backend.apps),
        manifest_path=str(manifest_path),
        code_root=str(manifest.root),
    )


def locate_unimportable_subject(raw_id: str) -> RemoveSubject | None:
    """不依赖 import 定位已卸载 / 插件目录中的包（墓碑优先，其次 plugins 目录清单）。"""

    tombstone = find_removed_package(raw_id)
    if tombstone is not None:
        return RemoveSubject(
            package_id=tombstone.package_id,
            version=tombstone.version,
            apps=tuple(tombstone.apps),
            manifest_path=str(tombstone.manifest_path),
            code_root=str(tombstone.code_root),
        )
    for candidate in _manifest_candidates():
        subject = _subject_from_manifest(candidate, raw_id)
        if subject is not None:
            return subject
    return None


def subject_from_config(raw_id: str, matched_entries: list[str]) -> RemoveSubject:
    """仅凭 ``config.yml`` 的 ``XADMIN_APPS`` 命中项构造移除目标（无可归档清单）。"""

    labels: list[str] = []
    for entry in matched_entries:
        label = str(entry).strip().split(".", 1)[0]
        if label and label not in labels:
            labels.append(label)
    return RemoveSubject(package_id=raw_id, version="", apps=tuple(labels or [raw_id]))
