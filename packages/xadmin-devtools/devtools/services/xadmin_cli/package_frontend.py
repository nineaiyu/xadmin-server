#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``.xadminpkg`` 前端 runtime 扩展产物收集：按 ``frontend/`` 前缀纳入归档与校验。"""

from __future__ import annotations

from pathlib import Path

from common.core.package import Problem

#: 归档内前端扩展产物条目前缀
FRONTEND_PREFIX = "frontend/"
#: 前端 runtime 扩展构建产物清单文件名
EXTENSION_MANIFEST_FILENAME = "xadmin.extension.json"


def _is_hidden(relative: str) -> bool:
    return any(part.startswith(".") for part in relative.split("/"))


def collect_frontend_files(frontend_dir: Path) -> tuple[list[tuple[str, bytes]], Problem | None]:
    """收集前端扩展构建产物并加上 ``frontend/`` 前缀（跳过符号链接 / 缓存 / 隐藏文件）。"""

    from .package_archive import _collect_files

    root = Path(frontend_dir).expanduser()
    problem_path = str(root)
    if not root.is_dir():
        return [], Problem(code="XADM-PKG-401", message=f"前端扩展目录不存在：{root}", path=problem_path)
    manifest_path = root / EXTENSION_MANIFEST_FILENAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return [], Problem(
            code="XADM-PKG-401",
            message=f"前端扩展目录缺少扩展清单 {EXTENSION_MANIFEST_FILENAME}：{root}",
            path=problem_path,
        )
    try:
        collected = _collect_files(root)
    except OSError as exc:
        return [], Problem(code="XADM-PKG-401", message=f"读取前端扩展目录失败：{exc}", path=problem_path)
    entries = [(f"{FRONTEND_PREFIX}{rel}", data) for rel, data in collected if rel != "" and not _is_hidden(rel)]
    entries.sort(key=lambda item: item[0])
    return entries, None
