#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``.xadminpkg`` 文件收集与默认忽略机制（纯路径匹配，不依赖第三方库）.

默认排除构建 / 缓存 / 虚拟环境 / 敏感文件；包根可放 ``.xadminignore``（每行一个
文件名 / 相对路径 glob，``#`` 注释）追加忽略项。``.xadminignore`` 自身不进归档。
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

IGNORE_FILENAME = ".xadminignore"

#: 字节码缓存目录 / 后缀（完整性扫描与打包默认忽略同源）
BYTECODE_DIR_NAMES = frozenset({"__pycache__"})
BYTECODE_SUFFIXES = (".pyc", ".pyo")

#: 默认排除的目录名（按目录名整段匹配）
EXCLUDED_DIRS = frozenset(
    {
        *BYTECODE_DIR_NAMES,
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        ".pytest_cache",
    }
)
#: 默认排除的目录后缀（``*.egg-info``）
EXCLUDED_DIR_SUFFIXES = (".egg-info",)
#: 默认排除的文件后缀（字节码 / 常见签名私钥）
EXCLUDED_SUFFIXES = (*BYTECODE_SUFFIXES, ".pem", ".key")
#: 默认排除的文件名（含打包控制文件）
EXCLUDED_NAMES = frozenset({".DS_Store", ".env", IGNORE_FILENAME})
#: ``.env.*`` 中不应误伤的正当模板文件
ENV_TEMPLATE_NAMES = frozenset({".env.example", ".env.sample", ".env.template"})


def read_ignore_patterns(root: Path) -> tuple[str, ...]:
    """读取包根 ``.xadminignore`` 的有效模式行（去空行 / ``#`` 注释）。"""

    path = Path(root) / IGNORE_FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ()
    patterns: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return tuple(patterns)


def _pattern_matches(relative: str, name: str, pattern: str) -> bool:
    cleaned = pattern.strip().lstrip("./")
    if not cleaned:
        return False
    target = cleaned.rstrip("/")
    if not target:
        return False
    if fnmatch.fnmatchcase(relative, target) or fnmatch.fnmatchcase(name, target):
        return True
    parts = relative.split("/")
    for index in range(1, len(parts)):
        prefix = "/".join(parts[:index])
        if fnmatch.fnmatchcase(prefix, target) or fnmatch.fnmatchcase(parts[index - 1], target):
            return True
    return False


def _is_ignored(relative: str, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    name = relative.rsplit("/", 1)[-1]
    return any(_pattern_matches(relative, name, pattern) for pattern in patterns)


def _excluded_dir_name(name: str) -> bool:
    return name in EXCLUDED_DIRS or name.endswith(EXCLUDED_DIR_SUFFIXES)


def _excluded_file_name(name: str) -> bool:
    if name in EXCLUDED_NAMES or name.endswith(EXCLUDED_SUFFIXES):
        return True
    if name.startswith(".env.") and name not in ENV_TEMPLATE_NAMES:
        return True
    return name.endswith(EXCLUDED_DIR_SUFFIXES)


def collect_files(root: Path) -> list[tuple[str, bytes]]:
    """收集包根下全部普通文件（按相对 POSIX 路径排序，跳过符号链接 / 默认排除项 / ``.xadminignore``）。"""

    resolved_root = root.resolve()
    patterns = read_ignore_patterns(resolved_root)
    entries: list[tuple[str, bytes]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current = Path(dirpath)
        relative_dir = current.relative_to(resolved_root).as_posix()
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            child_rel = f"{relative_dir}/{name}" if relative_dir != "." else name
            if _excluded_dir_name(name) or _is_ignored(child_rel, patterns) or (current / name).is_symlink():
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            if _excluded_file_name(filename):
                continue
            rel = f"{relative_dir}/{filename}" if relative_dir != "." else filename
            if _is_ignored(rel, patterns):
                continue
            path = current / filename
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve()
            if resolved_root not in resolved.parents:
                continue
            entries.append((path.relative_to(resolved_root).as_posix(), path.read_bytes()))
    entries.sort(key=lambda item: item[0])
    return entries
