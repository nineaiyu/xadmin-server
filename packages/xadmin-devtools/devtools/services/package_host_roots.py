#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""宿主前端仓扩展目录探测（``XADMIN_CLIENT_DIR`` / 同级 ``xadmin-client``），深检与四向对账共用。"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path

_SKIP_DIRS = frozenset({"tests", "migrations", "__pycache__", "node_modules", "dist", "build"})


def host_client_root() -> Path | None:
    """宿主前端仓根：``XADMIN_CLIENT_DIR`` 优先，否则同级 ``<workspace>/xadmin-client``。"""

    raw = os.environ.get("XADMIN_CLIENT_DIR", "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        return candidate if candidate.is_dir() else None
    try:
        from django.conf import settings

        project_dir = str(getattr(settings, "PROJECT_DIR", "") or "").strip()
    except Exception:  # noqa: BLE001 无 Django 配置时不做宿主前端仓探测
        project_dir = ""
    if not project_dir:
        return None
    candidate = Path(project_dir).expanduser().resolve().parent / "xadmin-client"
    return candidate if candidate.is_dir() else None


def host_extension_dirs(extension_name: str) -> list[Path]:
    """宿主前端仓 ``src/extensions/<dir>`` 已存在的目录（未声明扩展名返回空列表）。"""

    name = str(extension_name or "").strip()
    if not name:
        return []
    client_root = host_client_root()
    if client_root is None:
        return []
    candidate = client_root / "src" / "extensions" / name
    return [candidate] if candidate.is_dir() else []


def _skipped(parts: tuple[str, ...]) -> bool:
    return any(part in _SKIP_DIRS or part.startswith(".") for part in parts)


def runtime_extension_ids(roots: Sequence[Path]) -> set[str]:
    """扫描 roots 下 ``xadmin.extension.json`` 的扩展 id 集合（用于确认 runtime 前端目录存在）。"""

    ids: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("xadmin.extension.json"):
            if not path.is_file() or _skipped(path.relative_to(root).parts[:-1]):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and isinstance(data.get("id"), str):
                ids.add(data["id"])
    return ids
