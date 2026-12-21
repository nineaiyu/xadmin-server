#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""源码插件来源解析：本地目录 / zip / tar.gz / git 仓库安全落位到临时目录。

只负责获取与安全解包，不复制到目标项目、不访问数据库；清单校验由调用方执行。
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from devtools.services.xadmin_cli.archive_safety import (
    MAX_ARCHIVE_ENTRIES,
    MAX_COMPRESSED_BYTES,
    MAX_ENTRY_BYTES,
    MAX_TOTAL_BYTES,
    read_tar_gz_bounded,
    read_zip_bounded,
)

MANIFEST_FILENAME = "xadmin.json"
GIT_URL_RE = re.compile(r"^(?:https?://|ssh://|git@|git://|file://)", re.IGNORECASE)
_ZIP_SUFFIXES = (".zip",)
_TAR_GZ_SUFFIXES = (".tar.gz", ".tgz")
_TAR_SUFFIXES = (".tar",)
_MAX_MANIFEST_DEPTH = 2


class PluginSourceError(RuntimeError):
    """来源无法读取 / 解包失败 / 目录结构不是源码插件包。"""

    def __init__(self, message: str, *, code: str = "XADM-PKG-001") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ResolvedSource:
    """一次来源解析结果：``root`` 为可复制的分发根，退出上下文时清理临时目录。"""

    root: Path
    kind: str
    source: dict[str, Any] = field(default_factory=dict)
    _cleanup: Callable[[], None] | None = None

    def close(self) -> None:
        cleanup = self._cleanup
        self._cleanup = None
        if cleanup is not None:
            cleanup()


def _safe_member_name(name: str) -> bool:
    text = str(name or "").replace("\\", "/")
    if not text or text.startswith("/") or "\x00" in text:
        return False
    if re.match(r"^[A-Za-z]:", text):
        return False
    parts = PurePosixPath(text).parts
    return bool(parts) and all(part not in ("", ".", "..") for part in parts)


def _write_entries(root: Path, entries: dict[str, bytes]) -> None:
    base = root.resolve()
    for relative, data in entries.items():
        if not _safe_member_name(relative):
            raise PluginSourceError(f"压缩包包含非法路径：{relative!r}", code="XADM-PKG-444")
        target = (root / relative).resolve()
        if target != base and base not in target.parents:
            raise PluginSourceError(f"压缩包路径逃出解压目录：{relative!r}", code="XADM-PKG-444")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _read_tar_plain_bounded(archive_path: Path) -> dict[str, bytes]:
    try:
        if archive_path.stat().st_size > MAX_COMPRESSED_BYTES:
            raise PluginSourceError(f"插件压缩包大小超过上限：{MAX_COMPRESSED_BYTES} 字节", code="XADM-PKG-444")
        archive = tarfile.open(archive_path, mode="r:")
    except (OSError, tarfile.TarError) as exc:
        raise PluginSourceError(f"无法读取插件压缩包 {archive_path}：{exc}", code="XADM-PKG-444") from exc
    entries: dict[str, bytes] = {}
    total = 0
    try:
        with archive:
            for member in archive:
                name = member.name
                if member.isdir() and _safe_member_name(name):
                    continue
                if not member.isfile() or not _safe_member_name(name):
                    raise PluginSourceError(f"压缩包包含非法条目：{name!r}", code="XADM-PKG-444")
                if len(entries) >= MAX_ARCHIVE_ENTRIES:
                    raise PluginSourceError(f"压缩包条目数量超过上限：{MAX_ARCHIVE_ENTRIES}", code="XADM-PKG-444")
                size = int(member.size or 0)
                if size < 0 or size > MAX_ENTRY_BYTES:
                    raise PluginSourceError(f"压缩包单条目过大：{name}", code="XADM-PKG-444")
                if total + size > MAX_TOTAL_BYTES:
                    raise PluginSourceError(f"压缩包累计解压超过上限：{MAX_TOTAL_BYTES} 字节", code="XADM-PKG-444")
                if name in entries:
                    raise PluginSourceError(f"压缩包包含重复条目：{name}", code="XADM-PKG-444")
                handle = archive.extractfile(member)
                if handle is None:
                    raise PluginSourceError(f"无法读取压缩包条目：{name}", code="XADM-PKG-444")
                data = handle.read()
                if len(data) != size:
                    raise PluginSourceError(f"压缩包条目大小异常：{name}", code="XADM-PKG-444")
                total += len(data)
                entries[name] = data
    except PluginSourceError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise PluginSourceError(f"读取插件压缩包失败：{exc}", code="XADM-PKG-444") from exc
    return entries


def _extract_archive(archive_path: Path, dest: Path) -> None:
    name = archive_path.name.lower()
    if name.endswith(_ZIP_SUFFIXES):
        entries, messages = read_zip_bounded(archive_path, safe_name=_safe_member_name, label="插件压缩包")
        if entries is None:
            raise PluginSourceError("；".join(messages) or "插件压缩包非法", code="XADM-PKG-444")
    elif name.endswith(_TAR_GZ_SUFFIXES):
        entries, messages = read_tar_gz_bounded(archive_path, safe_name=_safe_member_name, label="插件压缩包")
        if entries is None:
            raise PluginSourceError("；".join(messages) or "插件压缩包非法", code="XADM-PKG-444")
    elif name.endswith(_TAR_SUFFIXES):
        entries = _read_tar_plain_bounded(archive_path)
    else:
        raise PluginSourceError(f"不支持的压缩包格式：{archive_path.name}（支持 .zip / .tar.gz / .tgz / .tar）")
    if not entries:
        raise PluginSourceError("插件压缩包为空", code="XADM-PKG-444")
    _write_entries(dest, entries)


def _manifest_candidates(root: Path) -> list[Path]:
    direct = root / MANIFEST_FILENAME
    if direct.is_file():
        return [direct]
    pattern = "*/" * 1 + MANIFEST_FILENAME
    candidates = sorted(root.glob(pattern))
    if candidates:
        return candidates
    pattern = "*/" * _MAX_MANIFEST_DEPTH + MANIFEST_FILENAME
    return sorted(root.glob(pattern))


def _find_distribution_root(path: Path) -> Path:
    directory = path.expanduser().resolve()
    if not directory.is_dir():
        raise PluginSourceError(f"插件路径不是目录：{directory}")
    if (directory / "pyproject.toml").is_file() and _manifest_candidates(directory):
        return directory
    if (directory / MANIFEST_FILENAME).is_file():
        parent = directory.parent
        if (parent / "pyproject.toml").is_file():
            return parent
        return directory
    if (directory / "pyproject.toml").is_file():
        if _manifest_candidates(directory):
            return directory
    candidates = _manifest_candidates(directory)
    if len(candidates) == 1:
        return directory
    if len(candidates) > 1:
        names = "、".join(item.parent.name for item in candidates)
        raise PluginSourceError(f"目录下存在多个 {MANIFEST_FILENAME}：{directory}（候选：{names}）")
    raise PluginSourceError(f"目录下没有 {MANIFEST_FILENAME} 或 pyproject.toml：{directory}（请传入源码插件包根目录）")


def _normalize_extracted_root(root: Path) -> Path:
    if (root / "pyproject.toml").is_file() or (root / MANIFEST_FILENAME).is_file():
        return root
    entries = [item for item in root.iterdir() if item.name not in {".DS_Store", "__MACOSX"}]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return root


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _clone_git(url: str, ref: str, dest: Path) -> str:
    git = shutil.which("git")
    if not git:
        raise PluginSourceError("未找到 git 命令，无法从 git 仓库安装插件")
    if ref:
        cmd = [git, "clone", "--depth", "1", "--branch", ref, "--", url, str(dest)]
    else:
        cmd = [git, "clone", "--depth", "1", "--", url, str(dest)]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
    if result.returncode != 0 and ref:
        # ref 可能是 commit SHA（--branch 不支持）：退回默认浅克隆后 fetch 指定 ref
        shutil.rmtree(dest, ignore_errors=True)
        base = [git, "clone", "--depth", "1", "--", url, str(dest)]
        base_result = subprocess.run(base, capture_output=True, text=True, check=False, timeout=180)
        if base_result.returncode != 0:
            detail = (base_result.stderr or base_result.stdout).strip()[-500:]
            raise PluginSourceError(f"git clone 失败：{detail or base_result.returncode}")
        fetch = subprocess.run(
            [git, "-C", str(dest), "fetch", "--depth", "1", "origin", ref],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
            cwd=str(dest),
        )
        checkout = (
            subprocess.run(
                [git, "-C", str(dest), "checkout", "--detach", "FETCH_HEAD"],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
                cwd=str(dest),
            )
            if fetch.returncode == 0
            else fetch
        )
        if checkout.returncode != 0:
            detail = (checkout.stderr or checkout.stdout).strip()[-500:]
            raise PluginSourceError(f"git checkout {ref} 失败：{detail or checkout.returncode}")
    elif result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise PluginSourceError(f"git clone 失败：{detail or result.returncode}")
    rev = subprocess.run(
        [git, "-C", str(dest), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        cwd=str(dest),
    )
    return (rev.stdout or "").strip() if rev.returncode == 0 else ""


def _is_git_target(target: str) -> bool:
    text = str(target or "").strip()
    return bool(GIT_URL_RE.match(text)) or text.endswith(".git")


@contextlib.contextmanager
def resolve_source(target: str, *, ref: str = "") -> Iterator[ResolvedSource]:
    """解析插件来源为可复制分发根；临时目录在上下文退出时清理。"""

    text = str(target or "").strip()
    if not text:
        raise PluginSourceError("插件来源不能为空")
    if _is_git_target(text):
        temp_root = Path(tempfile.mkdtemp(prefix="xadmin-plugin-git-"))
        repo_dir = temp_root / "repo"
        try:
            revision = _clone_git(text, str(ref or ""), repo_dir)
            package_root = _normalize_extracted_root(repo_dir)
            dist_root = _find_distribution_root(package_root)
            source = {"type": "git", "url": text, "ref": str(ref or ""), "revision": revision}
            yield ResolvedSource(root=dist_root, kind="git", source=source, _cleanup=lambda: _cleanup_dir(temp_root))
            return
        except BaseException:
            _cleanup_dir(temp_root)
            raise
    candidate = Path(text).expanduser()
    if candidate.is_dir():
        root = _find_distribution_root(candidate)
        yield ResolvedSource(root=root, kind="dir", source={"type": "dir", "path": str(candidate.resolve())})
        return
    if candidate.is_file():
        temp_root = Path(tempfile.mkdtemp(prefix="xadmin-plugin-archive-"))
        try:
            _extract_archive(candidate, temp_root)
            package_root = _normalize_extracted_root(temp_root)
            dist_root = _find_distribution_root(package_root)
            source = {"type": "archive", "path": str(candidate.resolve()), "sha256": _file_sha256(candidate)}
            yield ResolvedSource(
                root=dist_root, kind="archive", source=source, _cleanup=lambda: _cleanup_dir(temp_root)
            )
            return
        except BaseException:
            _cleanup_dir(temp_root)
            raise
    raise PluginSourceError(f"插件来源不存在：{candidate}")


def _cleanup_dir(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def read_pyproject_name(root: Path) -> str:
    """读取 ``pyproject.toml`` 的 ``[project].name``（无 / 非法返回空串）。"""

    path = Path(root) / "pyproject.toml"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="ignore")
    match = re.search(r'(?ms)^\[project\].*?^name\s*=\s*["\']([^"\']+)["\']', text)
    return match.group(1).strip() if match else ""


__all__ = [
    "MANIFEST_FILENAME",
    "PluginSourceError",
    "ResolvedSource",
    "read_pyproject_name",
    "resolve_source",
]
