#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件完整性复核的进程内结果缓存与廉价目录指纹.

缓存键包含包标识、安装记录摘要/版本、状态策略与落位目录（含前端扩展目录）的
目录指纹。指纹只做 ``scandir`` / ``lstat``：记录相对路径、文件类型、权限位、
大小、纳秒级 mtime 与 ctime、inode，不读取文件内容；任何改写、增删或目录切换
都会改变指纹使缓存失效。缓存条目有上限，命中时直接复用上次复核结果。
"""

from __future__ import annotations

import hashlib
import os
import stat
import threading
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: 进程内缓存条目上限（超出按写入顺序淘汰最旧条目）
MAX_CACHE_ENTRIES = 512

_CACHE: OrderedDict[str, tuple[str, Any]] = OrderedDict()
_CACHE_LOCK = threading.RLock()


def _field(installation: Any, key: str) -> str:
    if installation is None:
        return ""
    if isinstance(installation, Mapping):
        value = installation.get(key, "")
    else:
        value = getattr(installation, key, "")
    return str(value or "").strip()


def _entry_token(relative: str, info: os.stat_result) -> bytes:
    return (
        f"{relative}\0{stat.S_IFMT(info.st_mode):o}\0{info.st_mode & 0o7777:o}\0"
        f"{info.st_size}\0{info.st_mtime_ns}\0{info.st_ctime_ns}\0{info.st_ino}\n"
    ).encode("utf-8", "surrogateescape")


def _fingerprint_dir(directory: Path, prefix: str, digest: Any) -> None:
    try:
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda item: item.name)
            children: list[tuple[str, os.stat_result | None, int]] = []
            for child in entries:
                try:
                    children.append((child.name, child.stat(follow_symlinks=False), 0))
                except OSError as exc:
                    children.append((child.name, None, getattr(exc, "errno", 0) or 0))
    except OSError as exc:
        digest.update(f"{prefix}error:{getattr(exc, 'errno', 0) or 0}\n".encode())
        return
    for name, info, errno in children:
        relative = f"{prefix}{name}"
        if info is None:
            digest.update(f"{relative}error:{errno}\n".encode("utf-8", "surrogateescape"))
            continue
        digest.update(_entry_token(relative, info))
        if stat.S_ISDIR(info.st_mode):
            _fingerprint_dir(directory / name, f"{relative}/", digest)


def fingerprint_tree(root: Path) -> str:
    """计算目录树廉价指纹（不跟随符号链接、不读取文件内容）."""

    digest = hashlib.sha256()
    try:
        info = os.lstat(root)
    except OSError as exc:
        digest.update(f"root-missing:{getattr(exc, 'errno', 0) or 0}\0{root}\n".encode("utf-8", "surrogateescape"))
        return digest.hexdigest()
    digest.update(_entry_token(".", info))
    if stat.S_ISDIR(info.st_mode):
        _fingerprint_dir(root, "", digest)
    return digest.hexdigest()


def _lstat_token(path: Path) -> str:
    try:
        info = os.lstat(path)
    except OSError as exc:
        return f"missing:{getattr(exc, 'errno', 0) or 0}"
    return (
        f"{stat.S_IFMT(info.st_mode):o}:{info.st_mode & 0o7777:o}:"
        f"{info.st_ino}:{info.st_mtime_ns}:{info.st_ctime_ns}:{info.st_size}"
    )


def integrity_cache_key(package_id: str, install_root: str | Path, installation: Any, mode: str) -> str:
    """构造完整性复核缓存键（包含落位目录与前端扩展目录的目录指纹）."""

    root = Path(install_root)
    install_dir = root / package_id
    parts = [
        package_id,
        _field(installation, "version"),
        _field(installation, "artifact_sha256").lower(),
        _field(installation, "source"),
        mode,
        str(root.absolute()),
        _field(installation, "frontend_id"),
        _field(installation, "frontend_version"),
        _field(installation, "extensions_dir"),
        fingerprint_tree(install_dir),
    ]
    frontend_id = _field(installation, "frontend_id")
    frontend_version = _field(installation, "frontend_version")
    extensions_dir = _field(installation, "extensions_dir")
    if frontend_id and frontend_version and extensions_dir:
        frontend_root = Path(extensions_dir).expanduser() / frontend_id / frontend_version
        parts.extend(
            [
                _lstat_token(frontend_root),
                _lstat_token(frontend_root.parent),
                _lstat_token(frontend_root.parent.parent),
                fingerprint_tree(frontend_root),
            ]
        )
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()


def lookup_integrity_report(key: str) -> Any | None:
    """按缓存键读取已存复核结果（未命中返回 ``None``）."""

    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if item is None:
            return None
        _CACHE.move_to_end(key)
        return item[1]


def save_integrity_report(key: str, package_id: str, report: Any) -> None:
    """写入复核结果缓存，超过上限时淘汰最旧条目."""

    with _CACHE_LOCK:
        _CACHE[key] = (package_id, report)
        _CACHE.move_to_end(key)
        while len(_CACHE) > MAX_CACHE_ENTRIES:
            _CACHE.popitem(last=False)


def invalidate_integrity_cache(package_id: str | None = None) -> None:
    """清理进程内完整性缓存（``None`` 清空全部，否则只清理指定包）."""

    with _CACHE_LOCK:
        if package_id is None:
            _CACHE.clear()
            return
        stale = [key for key, (owner, _report) in _CACHE.items() if owner == package_id]
        for key in stale:
            _CACHE.pop(key, None)


__all__ = [
    "MAX_CACHE_ENTRIES",
    "fingerprint_tree",
    "integrity_cache_key",
    "invalidate_integrity_cache",
    "lookup_integrity_report",
    "save_integrity_report",
]
