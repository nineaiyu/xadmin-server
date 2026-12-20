#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展目录布局单一事实源（版本化 ``<id>/<version>/`` 与兼容一级 ``<id>/``）.

扫描、资产定位与安装 / 移除共用这里，避免多处各自实现布局回退；一级平铺布局
只做读取兼容、没有自动迁移，首次遇到时按根目录打一条弃用告警（进程内一次性）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from common.utils import get_logger

logger = get_logger(__name__)

EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"
EXTENSIONS_DIR_NAME = "extensions"
LAYOUT_VERSIONED = "versioned"
LAYOUT_FLAT = "flat"
_WARNED_FLAT_ROOTS: set[str] = set()


@dataclass(frozen=True)
class ManifestCandidate:
    """扫描到的清单文件及其目录段回退值（清单缺省字段时使用）。"""

    manifest_path: Path
    fallback_id: str
    fallback_version: str
    layout: str


def reset_layout_warnings() -> None:
    """清空一级布局弃用告警记录（测试隔离用）。"""

    _WARNED_FLAT_ROOTS.clear()


def warn_flat_layout_once(root: Path, manifest_path: Path) -> None:
    """一级平铺布局弃用告警（同一扩展根只告警一次）。"""

    key = str(root)
    if key in _WARNED_FLAT_ROOTS:
        return
    _WARNED_FLAT_ROOTS.add(key)
    logger.warning(
        "runtime 扩展使用已弃用的一级平铺布局：%s；请重新安装为 <id>/<version>/ 布局（无自动迁移）",
        manifest_path,
    )


def version_dir(root: Path, extension_id: str, version: str) -> Path:
    """规范版本化目录 ``<root>/<id>/<version>``。"""

    return root / extension_id / version


def flat_dir(root: Path, extension_id: str) -> Path:
    """兼容一级平铺目录 ``<root>/<id>``。"""

    return root / extension_id


def iter_manifest_candidates(root: Path) -> list[ManifestCandidate]:
    """收集两种布局的清单文件（版本化在前、一级兼容在后，按路径排序保持稳定）。"""

    versioned: list[ManifestCandidate] = []
    for manifest_path in sorted(root.glob(f"*/*/{EXTENSION_MANIFEST_FILENAME}")):
        if manifest_path.is_file():
            versioned.append(
                ManifestCandidate(
                    manifest_path=manifest_path,
                    fallback_id=manifest_path.parent.parent.name,
                    fallback_version=manifest_path.parent.name,
                    layout=LAYOUT_VERSIONED,
                )
            )
    flat: list[ManifestCandidate] = []
    for manifest_path in sorted(root.glob(f"*/{EXTENSION_MANIFEST_FILENAME}")):
        if manifest_path.is_file():
            warn_flat_layout_once(root, manifest_path)
            flat.append(
                ManifestCandidate(
                    manifest_path=manifest_path,
                    fallback_id=manifest_path.parent.name,
                    fallback_version="",
                    layout=LAYOUT_FLAT,
                )
            )
    return [*versioned, *flat]


def locate_version_dir(root: Path, extension_id: str, version: str) -> Path | None:
    """定位扩展目录：规范版本目录优先，缺失时回退一级平铺目录（调用方校验清单版本）."""

    candidate = version_dir(root, extension_id, version)
    if (candidate / EXTENSION_MANIFEST_FILENAME).is_file():
        return candidate
    legacy = flat_dir(root, extension_id)
    manifest_path = legacy / EXTENSION_MANIFEST_FILENAME
    if manifest_path.is_file():
        warn_flat_layout_once(root, manifest_path)
        return legacy
    return None


__all__ = [
    "EXTENSIONS_DIR_NAME",
    "EXTENSION_MANIFEST_FILENAME",
    "LAYOUT_FLAT",
    "LAYOUT_VERSIONED",
    "ManifestCandidate",
    "flat_dir",
    "iter_manifest_candidates",
    "locate_version_dir",
    "reset_layout_warnings",
    "version_dir",
    "warn_flat_layout_once",
]
