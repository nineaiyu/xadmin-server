#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""生命周期运行时通用推导（时间戳 / 清单根目录）."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from common.core.package import PackageManifest


def now_iso() -> str:
    """统一 UTC ISO 8601 时间戳。"""

    return datetime.now(UTC).isoformat()


def manifest_root(manifest: PackageManifest, fallback: Path | None = None) -> Path:
    """清单根目录（清单未带根时回退 ``fallback``）。"""

    root = getattr(manifest, "root", None)
    text = str(root) if isinstance(root, (str, Path)) else ""
    return Path(text) if text not in ("", ".") else (fallback if fallback is not None else Path())
