#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""源码插件安装台账与受管目录复制/备份辅助。

台账固定落 ``<server>/plugins/.xadmin-plugins.json``；插件后端/前端目录分别位于
``<server>/plugins/<id>/``（官方包为 ``<server>/packages/<dist>/``）与
``<client>/src/extensions/<ext>/``。所有替换先复制到 staging、旧目录移入备份目录。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LEDGER_RELATIVE = Path("plugins") / ".xadmin-plugins.json"
BACKUP_RELATIVE = Path("plugins") / ".xadmin-backups"
_SKIP_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "node_modules",
        "dist",
        "build",
        ".DS_Store",
        ".idea",
        ".vscode",
    }
)


class PluginLedgerError(ValueError):
    """台账读写或目录复制失败。"""


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def ledger_path(server_dir: Path) -> Path:
    return Path(server_dir) / LEDGER_RELATIVE


def load_ledger(server_dir: Path) -> dict[str, Any]:
    """读取安装台账（缺失返回空结构）；损坏时抛 ``PluginLedgerError``。"""

    path = ledger_path(server_dir)
    if not path.is_file():
        return {"version": 1, "plugins": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginLedgerError(f"读取插件安装台账失败：{path}（{exc}）") from exc
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        raise PluginLedgerError(f"插件安装台账格式非法：{path}")
    data.setdefault("version", 1)
    return data


def save_ledger(server_dir: Path, data: dict[str, Any]) -> None:
    path = ledger_path(server_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def hash_tree(root: Path) -> dict[str, str]:
    """目录内文件相对路径 → sha256（跳过缓存/版本库/依赖目录和符号链接）。"""

    base = Path(root)
    if not base.is_dir():
        return {}
    result: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(base)
        if any(part in _SKIP_NAMES or part.endswith(".egg-info") for part in relative.parts[:-1]):
            continue
        result[relative.as_posix()] = _sha256_file(path)
    return result


def changed_files(root: Path, recorded: dict[str, str]) -> list[str]:
    """记录的相对路径中内容已变或已缺失的文件列表。"""

    base = Path(root)
    changed: list[str] = []
    for relative, digest in sorted((recorded or {}).items()):
        target = base / relative
        if not target.is_file() or _sha256_file(target) != digest:
            changed.append(relative)
    return changed


def _ignore_names(directory: str, names: list[str]) -> set[str]:
    base = Path(directory)
    ignored: set[str] = set()
    for name in names:
        if name in _SKIP_NAMES or name.endswith(".egg-info") or name.endswith(".pyc"):
            ignored.add(name)
            continue
        candidate = base / name
        if candidate.is_symlink():
            ignored.add(name)
    return ignored


def copy_plugin_tree(source: Path, destination: Path) -> None:
    """把插件目录复制到目标（忽略缓存/依赖/符号链接），保留文件内容。"""

    shutil.copytree(
        Path(source),
        Path(destination),
        ignore=_ignore_names,
        symlinks=False,
        dirs_exist_ok=True,
        copy_function=shutil.copy2,
    )


def backup_root(server_dir: Path) -> Path:
    return Path(server_dir) / BACKUP_RELATIVE


def _backup_destination(server_dir: Path, name: str) -> Path:
    root = backup_root(server_dir)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    candidate = root / f"{name}-{stamp}-{uuid.uuid4().hex[:6]}"
    return candidate


def install_directory(
    source: Path,
    destination: Path,
    *,
    server_dir: Path,
    backup_name: str,
) -> Path | None:
    """staging 复制 + 旧目录备份 + 原子替换；返回旧目录备份路径（无旧目录为 None）。"""

    source_path = Path(source)
    dest = Path(destination)
    if not source_path.is_dir():
        raise PluginLedgerError(f"源目录不存在：{source_path}")
    if dest.exists() and not dest.is_dir():
        raise PluginLedgerError(f"目标路径不是目录：{dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".{dest.name}.staging-{uuid.uuid4().hex[:8]}"
    backup: Path | None = None
    try:
        copy_plugin_tree(source_path, staging)
        if dest.exists():
            backup = _backup_destination(server_dir, backup_name)
            shutil.move(str(dest), str(backup))
        try:
            os.replace(staging, dest)
        except OSError:
            if backup is not None and backup.exists() and not dest.exists():
                shutil.move(str(backup), str(dest))
                backup = None
            raise
        return backup
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise


def move_to_backup(directory: Path, *, server_dir: Path, name: str) -> Path:
    """把目录移动到备份区（删除/卸载/失败恢复路径），返回备份路径。"""

    source = Path(directory)
    backup = _backup_destination(server_dir, name)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(backup))
    return backup


def restore_backup(backup: Path | None, destination: Path) -> None:
    if backup is None or not Path(backup).exists():
        return
    dest = Path(destination)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(backup), str(dest))


__all__ = [
    "BACKUP_RELATIVE",
    "LEDGER_RELATIVE",
    "PluginLedgerError",
    "backup_root",
    "changed_files",
    "copy_plugin_tree",
    "hash_tree",
    "install_directory",
    "ledger_path",
    "load_ledger",
    "move_to_backup",
    "restore_backup",
    "save_ledger",
    "utc_now_iso",
]
