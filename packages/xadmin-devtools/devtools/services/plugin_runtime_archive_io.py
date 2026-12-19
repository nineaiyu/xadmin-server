#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件归档落盘辅助：成员读取 / 安全解包 / 清单校验 / 目标替换与回滚。"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.plugin_runtime_history import archive_target, prune_history

from .plugin_runtime_integrity import INSTALLED_CHECKSUMS_FILENAME
from .plugin_runtime_integrity_cache import invalidate_integrity_cache
from .xadmin_cli.archive_safety import read_zip_bounded
from .xadmin_cli.package_archive import CHECKSUMS_ENTRY, FILES_PREFIX, MANIFEST_ENTRY
from .xadmin_cli.package_frontend import FRONTEND_PREFIX

_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def safe_relative(name: str) -> bool:
    """相对路径安全校验：拒绝空段 / ``.`` / ``..`` / 反斜杠 / 绝对路径与盘符。"""

    if not name or name.startswith("/") or "\\" in name or _DRIVE_PREFIX.match(name):
        return False
    return all(part not in ("", ".", "..") for part in name.split("/"))


def cleanup_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def read_archive_members(archive_path: Path) -> tuple[dict[str, bytes] | None, Problem | None]:
    """有界流式读取归档，仅返回 manifest / checksums / files / frontend 成员."""

    entries, messages = read_zip_bounded(archive_path, safe_name=safe_relative, label="归档")
    if entries is None:
        return (
            None,
            Problem(code="XADM-PKG-401", message=f"读取归档失败：{'；'.join(messages)}", path=str(archive_path)),
        )
    members = {
        name: data
        for name, data in entries.items()
        if name in (MANIFEST_ENTRY, CHECKSUMS_ENTRY) or name.startswith((FILES_PREFIX, FRONTEND_PREFIX))
    }
    if MANIFEST_ENTRY not in members:
        return None, Problem(code="XADM-PKG-401", message="归档缺少 manifest.json", path=str(archive_path))
    return members, None


def write_members(members: dict[str, bytes], temp_root: Path, archive_path: str) -> Problem | None:
    for name, data in members.items():
        if not name.startswith(FILES_PREFIX):
            continue
        relative = name[len(FILES_PREFIX) :]
        if not safe_relative(relative):
            return Problem(code="XADM-PKG-401", message=f"归档包含非法条目：{name!r}", path=archive_path)
        target = temp_root / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            return Problem(code="XADM-PKG-409", message=f"解包文件失败：{exc}", path=archive_path)
    try:
        (temp_root / MANIFEST_FILENAME).write_bytes(members[MANIFEST_ENTRY])
        # 保留归档校验和清单供落位后的本地完整性复核（隐藏文件，不参与包发现）
        checksums = members.get(CHECKSUMS_ENTRY)
        if checksums is not None:
            (temp_root / INSTALLED_CHECKSUMS_FILENAME).write_bytes(checksums)
    except OSError as exc:
        return Problem(code="XADM-PKG-409", message=f"写入清单失败：{exc}", path=archive_path)
    return None


def validate_extracted(temp_root: Path, archive_path: str, package_id: str) -> tuple[str, str, Problem | None]:
    try:
        manifest = load_package_manifest(temp_root)
    except (PackageManifestError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "") or "XADM-PKG-401"
        return "", "", Problem(code=code, message=f"归档清单非法：{exc}", package=package_id, path=archive_path)
    if manifest.id != package_id:
        return (
            manifest.id,
            manifest.version,
            Problem(
                code="XADM-PKG-401",
                message=f"归档清单 id 不一致：manifest.json={package_id} / xadmin.json={manifest.id}",
                package=package_id,
                path=archive_path,
            ),
        )
    problems = validate_package_manifest(
        manifest,
        host_version=host_version(),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    if problems:
        first = problems[0]
        message = "；".join(f"[{item.code}] {item.message}" for item in problems)
        return (
            manifest.id,
            manifest.version,
            Problem(code=first.code, message=f"归档清单校验失败：{message}", package=manifest.id, path=archive_path),
        )
    return manifest.id, manifest.version, None


def current_version(target_dir: Path) -> str:
    try:
        return str(load_package_manifest(target_dir).version)
    except (PackageManifestError, OSError, ValueError):
        return ""


def target_conflict(target_dir: Path, overwrite: bool, package_id: str) -> Problem | None:
    """目标目录已存在且未允许覆盖时返回 ``XADM-PKG-409`` 问题。"""

    if not target_dir.exists() or overwrite:
        return None
    return Problem(
        code="XADM-PKG-409",
        message=f"插件已存在：{target_dir}（覆盖请使用 --force 或 overwrite=True）",
        package=package_id,
        path=str(target_dir),
    )


def replace_target(
    temp_root: Path, target_dir: Path, root: Path, package_id: str, archive_path: str
) -> tuple[Problem | None, Path | None]:
    """原子替换插件目录，返回 ``(问题, 旧目录备份路径)`` 供前端失败时回滚。"""

    backup: Path | None = None
    try:
        if target_dir.exists():
            if not target_dir.is_dir():
                return (
                    Problem(
                        code="XADM-PKG-409",
                        message=f"目标路径已存在且不是目录：{target_dir}",
                        package=package_id,
                        path=str(target_dir),
                    ),
                    None,
                )
            backup = archive_target(root, target_dir, package_id, current_version(target_dir))
        os.replace(temp_root, target_dir)
    except OSError as exc:
        if backup is not None and backup.exists() and not target_dir.exists():
            try:
                os.replace(backup, target_dir)
            except OSError:
                pass
        return (
            Problem(
                code="XADM-PKG-409",
                message=f"替换插件目录失败：{exc}",
                package=package_id,
                path=archive_path,
            ),
            None,
        )
    if backup is not None:
        prune_history(root, package_id)
    invalidate_integrity_cache(package_id)
    return None, backup


def rollback_backend(target_dir: Path, backup: Path | None) -> None:
    """前端扩展安装失败时把后端插件目录恢复为替换前状态，并清理本次新增历史记录。"""

    if target_dir.is_dir() and not target_dir.is_symlink():
        shutil.rmtree(target_dir, ignore_errors=True)
    elif target_dir.exists() or target_dir.is_symlink():
        try:
            target_dir.unlink()
        except OSError:
            pass
    if backup is None:
        return
    history_base = backup.parent
    if backup.exists():
        try:
            os.replace(backup, target_dir)
        except OSError:
            return
    for candidate in (history_base, history_base.parent):
        try:
            candidate.rmdir()
        except OSError:
            pass
    invalidate_integrity_cache(target_dir.name)
