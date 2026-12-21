#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""归档读取的安全限额（zip / tar.gz），在解压前按声明大小与流式实际大小双重约束.

- 条目数量、单条目解压大小、累计解压大小、压缩包大小与压缩比都有上限；
- 单条目按 64 KiB 分块解压并逐块计数，声明大小与实际不符立即中止；
- 路径穿越 / 符号链接 / 设备文件等由调用方提供的 ``safe_name`` 与成员类型判定。
"""

from __future__ import annotations

import gzip
import io
import lzma
import tarfile
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

MAX_ARCHIVE_ENTRIES = 4096
MAX_ENTRY_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_COMPRESSED_BYTES = 128 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
RATIO_MIN_BYTES = 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024
MAX_TAR_METADATA_BYTES = 1024 * 1024
MAX_TAR_STREAM_BYTES = MAX_TOTAL_BYTES + MAX_ARCHIVE_ENTRIES * 4096


class _ArchiveLimitError(Exception):
    """达到归档安全限额或声明与实际不符。"""


def load_bounded(path: Path, *, label: str) -> tuple[bytes | None, str | None]:
    """按压缩包上限整读一次（先看 stat 大小，避免为超限文件分配内存）。"""

    try:
        size = path.stat().st_size
    except OSError as exc:
        return None, f"无法读取{label}：{exc}"
    if size > MAX_COMPRESSED_BYTES:
        return None, f"{label}压缩包大小超过上限：{size} > {MAX_COMPRESSED_BYTES} 字节"
    try:
        return path.read_bytes(), None
    except OSError as exc:
        return None, f"无法读取{label}：{exc}"


def _read_member(stream: Any, *, declared: int, remaining: int, field: str) -> bytes:
    if remaining < 0:
        raise _ArchiveLimitError(f"{field} 累计解压大小超过上限")
    cap = min(declared, MAX_ENTRY_BYTES, remaining)
    data = bytearray()
    while True:
        chunk = stream.read(READ_CHUNK_BYTES)
        if not chunk:
            break
        if len(data) + len(chunk) > cap:
            raise _ArchiveLimitError(f"{field} 实际解压大小超过声明或上限")
        data.extend(chunk)
    if len(data) != declared:
        raise _ArchiveLimitError(f"{field} 实际解压大小与声明不一致（{len(data)} != {declared}）")
    return bytes(data)


def _check_ratio(label: str, total: int, compressed_size: int) -> str | None:
    if total > RATIO_MIN_BYTES and compressed_size > 0 and total > compressed_size * MAX_COMPRESSION_RATIO:
        return (
            f"{label}累计解压大小与压缩包大小之比超过上限：{total} > {compressed_size} × {MAX_COMPRESSION_RATIO} 字节"
        )
    return None


class _BoundedTarStream:
    """限制 tar 解压流的单次读取与累计解压量，防止元数据头绕过条目检查。"""

    def __init__(self, raw: bytes) -> None:
        self._gzip = gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb")
        self._consumed = 0

    def _charge(self, amount: int) -> None:
        if amount < 0 or self._consumed + amount > MAX_TAR_STREAM_BYTES:
            raise _ArchiveLimitError(
                f"tar 累计解压流超过上限：{self._consumed + max(amount, 0)} > {MAX_TAR_STREAM_BYTES} 字节"
            )
        self._consumed += amount

    def read(self, size: int = -1) -> bytes:
        if size < 0 or size > MAX_TAR_METADATA_BYTES:
            raise _ArchiveLimitError(f"tar 单次读取大小超过上限：{size} > {MAX_TAR_METADATA_BYTES} 字节")
        data = self._gzip.read(size)
        self._charge(len(data))
        return data

    def tell(self) -> int:
        return int(self._gzip.tell())

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        current = self.tell()
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = current + offset
        else:
            raise _ArchiveLimitError("tar 解压流不支持从末尾定位")
        if target < 0 or target > MAX_TAR_STREAM_BYTES:
            raise _ArchiveLimitError(f"tar 解压流定位越界：{target}")
        self._charge(abs(target - current))
        return int(self._gzip.seek(target, io.SEEK_SET))

    def close(self) -> None:
        self._gzip.close()


def read_zip_bounded(
    archive_path: Path,
    *,
    safe_name: Callable[[str], bool],
    label: str,
) -> tuple[dict[str, bytes] | None, list[str]]:
    """限量读取 zip 归档（目录条目按既有约定视为非法条目）。"""

    try:
        archive_size = archive_path.stat().st_size
        if archive_size > MAX_COMPRESSED_BYTES:
            return None, [f"{label}压缩包大小超过上限：{archive_size} > {MAX_COMPRESSED_BYTES} 字节"]
        archive = zipfile.ZipFile(archive_path)
    except (OSError, zipfile.BadZipFile) as exc:
        return None, [f"无法读取{label} {archive_path}：{exc}"]
    messages: list[str] = []
    entries: dict[str, bytes] = {}
    total = 0
    try:
        with archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                return None, [f"{label}条目数量超过上限：{len(infos)} > {MAX_ARCHIVE_ENTRIES}"]
            for info in infos:
                name = info.filename
                if not safe_name(name) or info.is_dir():
                    messages.append(f"{label}包含非法条目：{name!r}")
                    continue
                if name in entries:
                    messages.append(f"{label}包含重复条目：{name}")
                    continue
                declared = int(info.file_size or 0)
                compressed = int(info.compress_size or 0)
                if declared < 0:
                    return None, [f"{label}条目声明大小非法：{name}"]
                if declared > MAX_ENTRY_BYTES:
                    return None, [f"{label}单条目解压大小超过上限：{name}（{declared} > {MAX_ENTRY_BYTES} 字节）"]
                if total + declared > MAX_TOTAL_BYTES:
                    return None, [f"{label}累计解压大小超过上限：{total + declared} > {MAX_TOTAL_BYTES} 字节"]
                if declared > RATIO_MIN_BYTES and declared > max(compressed, 1) * MAX_COMPRESSION_RATIO:
                    return None, [
                        f"{label}条目压缩比超过上限：{name}（{declared} > {max(compressed, 1)} × "
                        f"{MAX_COMPRESSION_RATIO}）"
                    ]
                ratio_problem = _check_ratio(label, total + declared, archive_size)
                if ratio_problem:
                    return None, [ratio_problem]
                try:
                    with archive.open(info) as stream:
                        data = _read_member(
                            stream,
                            declared=declared,
                            remaining=MAX_TOTAL_BYTES - total,
                            field=f"{label}条目 {name}",
                        )
                except _ArchiveLimitError as exc:
                    return None, [str(exc)]
                except (
                    zipfile.BadZipFile,
                    OSError,
                    RuntimeError,
                    NotImplementedError,
                    zlib.error,
                    lzma.LZMAError,
                    EOFError,
                ) as exc:
                    messages.append(f"读取{label}条目 {name} 失败：{exc}")
                    continue
                total += len(data)
                entries[name] = data
    except (
        zipfile.BadZipFile,
        OSError,
        RuntimeError,
        NotImplementedError,
        zlib.error,
        lzma.LZMAError,
        EOFError,
    ) as exc:
        return None, [f"无法读取{label} {archive_path}：{exc}"]
    if messages:
        return None, messages
    return entries, []


def _tar_header_error(label: str, bundle_path: Path, exc: BaseException) -> str:
    """归一化 tar 元数据头超限/畸形报错（Python 3.14.10+ 会在读取 PAX 头时提前抛
    EOFHeaderError "end of file header"，旧版则触发流式读取上限）。"""
    detail = str(exc)
    if (
        isinstance(exc, tarfile.EOFHeaderError)
        or "end of file header" in detail
        or "tar 单次读取大小超过上限" in detail
    ):
        return f"{label} tar 元数据头非法或超过大小上限：{detail}"
    return f"无法读取{label} {bundle_path}：{detail}"


def read_tar_gz_bounded(
    bundle_path: Path,
    *,
    safe_name: Callable[[str], bool],
    label: str,
    raw: bytes | None = None,
    skip_directories: bool = True,
) -> tuple[dict[str, bytes] | None, list[str]]:
    """限量读取 tar.gz（可按需复用已读取的压缩字节，避免整文件二次读取）。"""

    if raw is None:
        raw, error = load_bounded(bundle_path, label=label)
        if raw is None:
            return None, [f"无法读取{label} {bundle_path}：{error}"]
    compressed_size = len(raw)
    if compressed_size > MAX_COMPRESSED_BYTES:
        return None, [f"{label}压缩包大小超过上限：{compressed_size} > {MAX_COMPRESSED_BYTES} 字节"]
    stream = _BoundedTarStream(raw)
    try:
        archive = tarfile.open(fileobj=cast(Any, stream), mode="r:")
    except (OSError, tarfile.TarError, EOFError, zlib.error, _ArchiveLimitError) as exc:
        stream.close()
        return None, [_tar_header_error(label, bundle_path, exc)]
    messages: list[str] = []
    entries: dict[str, bytes] = {}
    total = 0
    declared_total = 0
    count = 0
    try:
        with archive:
            for member in archive:
                count += 1
                if count > MAX_ARCHIVE_ENTRIES:
                    return None, [f"{label}条目数量超过上限：> {MAX_ARCHIVE_ENTRIES}"]
                name = member.name
                if skip_directories and member.isdir() and safe_name(name):
                    continue
                if not member.isfile() or not safe_name(name):
                    messages.append(f"{label}包含非法条目：{name!r}")
                    continue
                if name in entries:
                    messages.append(f"{label}包含重复条目：{name}")
                    continue
                declared = int(member.size or 0)
                if declared < 0:
                    return None, [f"{label}条目声明大小非法：{name}"]
                if declared > MAX_ENTRY_BYTES:
                    return None, [f"{label}单条目解压大小超过上限：{name}（{declared} > {MAX_ENTRY_BYTES} 字节）"]
                if total + declared > MAX_TOTAL_BYTES:
                    return None, [f"{label}累计解压大小超过上限：{total + declared} > {MAX_TOTAL_BYTES} 字节"]
                declared_total += declared
                ratio_problem = _check_ratio(label, declared_total, compressed_size)
                if ratio_problem:
                    return None, [ratio_problem]
                extracted = archive.extractfile(member)
                if extracted is None:
                    messages.append(f"读取{label}条目失败：{name}")
                    continue
                try:
                    data = _read_member(
                        extracted,
                        declared=declared,
                        remaining=MAX_TOTAL_BYTES - total,
                        field=f"{label}条目 {name}",
                    )
                except _ArchiveLimitError as exc:
                    return None, [str(exc)]
                except (OSError, tarfile.TarError, EOFError, zlib.error) as exc:
                    messages.append(f"读取{label}条目 {name} 失败：{exc}")
                    continue
                total += len(data)
                entries[name] = data
    except (OSError, tarfile.TarError, EOFError, zlib.error, _ArchiveLimitError) as exc:
        return None, [_tar_header_error(label, bundle_path, exc)]
    finally:
        stream.close()
    if messages:
        return None, messages
    return entries, []
