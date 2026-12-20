#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""runtime 扩展构建产物归档：安全解包与打包（纯文件系统，不访问数据库）.

上传安装与 CLI ``extension pack`` 共用：解包拒绝路径穿越 / 绝对路径 / 符号链接 /
重复条目，并对条目数与解压总大小设上限（基本 zip bomb 防护）；打包按
``<id>/<version>/...`` 布局写出清单与全部已声明文件。
"""

from __future__ import annotations

import os
import stat
import tempfile
import zipfile
from pathlib import Path

from common.core.package import Problem
from devtools.services.extensions_store import (
    EXTENSION_MANIFEST_FILENAME,
    is_safe_relative_extension_path,
)

from .xadmin_cli.archive_safety import (
    MAX_ARCHIVE_ENTRIES,
    MAX_COMPRESSED_BYTES,
    MAX_COMPRESSION_RATIO,
    MAX_ENTRY_BYTES,
    MAX_TOTAL_BYTES,
    RATIO_MIN_BYTES,
)

#: 兼容别名：解压后总大小上限（与统一归档读取限额同源，128 MiB）
MAX_ARCHIVE_UNCOMPRESSED_BYTES = MAX_TOTAL_BYTES
_CHUNK_SIZE = 1024 * 1024


def _problem(code: str, message: str, *, package: str = "", path: str = "") -> Problem:
    return Problem(code=code, message=message, package=package, path=path)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _member_relative_path(info: zipfile.ZipInfo) -> str | None:
    """把 zip 条目名归一为安全相对路径；非法（绝对 / 穿越 / 反斜杠等）返回 None."""

    name = info.filename
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        return None
    trimmed = name[:-1] if info.is_dir() and name.endswith("/") else name
    if not trimmed or not is_safe_relative_extension_path(trimmed):
        return None
    return trimmed


def _open_zip(archive: Path) -> tuple[zipfile.ZipFile | None, Problem | None]:
    try:
        return zipfile.ZipFile(archive), None
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, ValueError) as exc:
        return None, _problem("XADM-PKG-401", f"读取归档失败：{exc}", path=str(archive))


def _validate_members(
    archive: zipfile.ZipFile, archive_text: str, compressed_size: int
) -> tuple[list[tuple[zipfile.ZipInfo, str]], Problem | None]:
    infos = archive.infolist()
    if len(infos) > MAX_ARCHIVE_ENTRIES:
        return [], _problem("XADM-PKG-401", f"归档条目过多（上限 {MAX_ARCHIVE_ENTRIES}）", path=archive_text)
    seen: set[str] = set()
    members: list[tuple[zipfile.ZipInfo, str]] = []
    declared_total = 0
    for info in infos:
        if _is_symlink(info):
            return [], _problem("XADM-PKG-401", f"归档包含符号链接：{info.filename}", path=archive_text)
        relative = _member_relative_path(info)
        if relative is None:
            return [], _problem("XADM-PKG-401", f"归档包含非法条目：{info.filename!r}", path=archive_text)
        if info.is_dir():
            continue
        if relative in seen:
            return [], _problem("XADM-PKG-401", f"归档包含重复条目：{relative}", path=archive_text)
        seen.add(relative)
        declared = max(int(info.file_size or 0), 0)
        if declared > MAX_ENTRY_BYTES:
            return [], _problem(
                "XADM-PKG-401",
                f"归档单条目解压大小超过上限：{relative}（{declared} > {MAX_ENTRY_BYTES} 字节）",
                path=archive_text,
            )
        if declared > RATIO_MIN_BYTES:
            compressed = max(int(info.compress_size or 0), 1)
            if declared > compressed * MAX_COMPRESSION_RATIO:
                return [], _problem(
                    "XADM-PKG-401",
                    f"归档条目压缩比超过上限：{relative}（{declared} > {compressed} × {MAX_COMPRESSION_RATIO}）",
                    path=archive_text,
                )
        declared_total += declared
        if declared_total > MAX_TOTAL_BYTES:
            return [], _problem("XADM-PKG-401", "归档解压大小超过限制", path=archive_text)
        if (
            declared_total > RATIO_MIN_BYTES
            and compressed_size > 0
            and declared_total > compressed_size * MAX_COMPRESSION_RATIO
        ):
            return [], _problem("XADM-PKG-401", "归档压缩比超过上限", path=archive_text)
        members.append((info, relative))
    return members, None


def _extract_members(
    archive: zipfile.ZipFile,
    members: list[tuple[zipfile.ZipInfo, str]],
    dest: Path,
    archive_text: str,
) -> Problem | None:
    total = 0
    for info, relative in members:
        target = dest / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("wb") as sink:
                while True:
                    chunk = source.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_TOTAL_BYTES:
                        return _problem("XADM-PKG-401", "归档解压大小超过限制", path=archive_text)
                    sink.write(chunk)
        except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
            return _problem("XADM-PKG-401", f"解包归档失败：{exc}", path=archive_text)
    return None


def extract_extension_archive(archive_path: str | Path, dest_dir: str | Path) -> Problem | None:
    """安全解包扩展 zip 到 ``dest_dir``；失败返回结构化问题（``XADM-PKG-401``）。"""

    archive = Path(archive_path)
    archive_text = str(archive)
    if not archive.is_file():
        return _problem("XADM-PKG-401", f"归档不存在：{archive}", path=archive_text)
    try:
        compressed_size = archive.stat().st_size
    except OSError as exc:
        return _problem("XADM-PKG-401", f"读取归档失败：{exc}", path=archive_text)
    if compressed_size > MAX_COMPRESSED_BYTES:
        return _problem(
            "XADM-PKG-401",
            f"归档压缩包大小超过上限：{compressed_size} > {MAX_COMPRESSED_BYTES} 字节",
            path=archive_text,
        )
    dest = Path(dest_dir)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _problem("XADM-PKG-409", f"创建解包目录失败：{exc}", path=str(dest))
    archive_handle, problem = _open_zip(archive)
    if archive_handle is None:
        return problem
    with archive_handle:
        members, validation = _validate_members(archive_handle, archive_text, compressed_size)
        if validation is not None:
            return validation
        return _extract_members(archive_handle, members, dest, archive_text)


def locate_built_extension_dir(root: str | Path) -> Path | None:
    """在解包目录中定位唯一构建产物目录（根目录清单或 ``<id>/<version>/`` 布局）。"""

    base = Path(root)
    if (base / EXTENSION_MANIFEST_FILENAME).is_file():
        return base
    candidates = sorted(
        manifest.parent for manifest in base.glob(f"*/*/{EXTENSION_MANIFEST_FILENAME}") if manifest.is_file()
    )
    return candidates[0] if len(candidates) == 1 else None


def write_extension_zip(
    built_dir: str | Path,
    *,
    extension_id: str,
    version: str,
    files: dict[str, str],
    output: str | Path,
) -> Problem | None:
    """把已校验构建产物按 ``<id>/<version>/...`` 布局打成 zip（临时文件 + 原子替换）。"""

    built = Path(built_dir)
    target = Path(output)
    prefix = f"{extension_id}/{version}/"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".extension-", suffix=".zip", dir=str(target.parent))
        os.close(fd)
    except OSError as exc:
        return _problem("XADM-PKG-001", f"创建归档临时文件失败：{exc}", package=extension_id, path=str(target))
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            manifest_path = built / EXTENSION_MANIFEST_FILENAME
            archive.write(manifest_path, arcname=f"{prefix}{EXTENSION_MANIFEST_FILENAME}")
            for relative in sorted(files):
                source = built / relative
                if source.is_symlink() or not source.is_file():
                    raise OSError(f"源文件不可用：{relative}")
                archive.write(source, arcname=f"{prefix}{relative}")
        os.replace(temp_path, target)
    except (OSError, zipfile.BadZipFile, ValueError) as exc:
        temp_path.unlink(missing_ok=True)
        return _problem("XADM-PKG-001", f"写入扩展归档失败：{exc}", package=extension_id, path=str(target))
    return None
