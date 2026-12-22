#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展目录布局单一事实源（规范版本化 ``<id>/<version>/``）.

扫描、资产定位与安装 / 移除共用这里，避免多处各自实现布局解析。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"
EXTENSIONS_DIR_NAME = "extensions"
LAYOUT_VERSIONED = "versioned"


@dataclass(frozen=True)
class ManifestCandidate:
    """扫描到的清单文件及其目录段回退值（清单缺省字段时使用）。"""

    manifest_path: Path
    fallback_id: str
    fallback_version: str
    layout: str = LAYOUT_VERSIONED


def version_dir(root: Path, extension_id: str, version: str) -> Path:
    """规范版本化目录 ``<root>/<id>/<version>``。"""

    return root / extension_id / version


def iter_manifest_candidates(root: Path) -> list[ManifestCandidate]:
    """收集版本化布局的清单文件（按路径排序保持稳定）。"""

    return [
        ManifestCandidate(
            manifest_path=manifest_path,
            fallback_id=manifest_path.parent.parent.name,
            fallback_version=manifest_path.parent.name,
        )
        for manifest_path in sorted(root.glob(f"*/*/{EXTENSION_MANIFEST_FILENAME}"))
        if manifest_path.is_file()
    ]


def locate_version_dir(root: Path, extension_id: str, version: str) -> Path | None:
    """定位扩展目录（版本化布局）；调用方校验清单版本。"""

    candidate = version_dir(root, extension_id, version)
    if (candidate / EXTENSION_MANIFEST_FILENAME).is_file():
        return candidate
    return None


__all__ = [
    "EXTENSIONS_DIR_NAME",
    "EXTENSION_MANIFEST_FILENAME",
    "LAYOUT_VERSIONED",
    "ManifestCandidate",
    "iter_manifest_candidates",
    "locate_version_dir",
    "version_dir",
]
