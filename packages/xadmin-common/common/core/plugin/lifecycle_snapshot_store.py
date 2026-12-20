#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件源码快照的临时目录物化与清理（热回滚隔离加载）."""

from __future__ import annotations

import atexit
import shutil
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from common.utils import get_logger

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_snapshot import ModuleSnapshot

logger = get_logger(__name__)

#: 快照临时目录前缀（便于观测与清理核对）
SNAPSHOT_DIR_PREFIX = "xadmin_plugin_snapshot_"
#: 进程内仍存活的快照临时目录（进程退出时 best-effort 兜底清理残留）
_ACTIVE_SNAPSHOT_DIRS: set[Path] = set()
_ACTIVE_SNAPSHOT_LOCK = threading.Lock()


def _cleanup_active_snapshot_dirs() -> None:
    with _ACTIVE_SNAPSHOT_LOCK:
        paths = list(_ACTIVE_SNAPSHOT_DIRS)
    for path in paths:
        cleanup_snapshot_dir(path)


atexit.register(_cleanup_active_snapshot_dirs)


def snapshot_entry_name(snapshot: ModuleSnapshot) -> str:
    """入口模块在快照目录中的相对路径（缺省回落文件名 / ``plugin.py``）。"""

    if snapshot.entry:
        return snapshot.entry
    return snapshot.module_file.name or "plugin.py"


def _safe_relative(relative: str) -> Path | None:
    path = Path(relative)
    if not relative or path.is_absolute() or any(part in ("..", "") for part in path.parts):
        return None
    return path


def materialize_snapshot(snapshot: ModuleSnapshot) -> Path:
    """把快照全部文件写入独立临时目录并返回根路径（入口、辅助模块与资源保持相对布局）。"""

    root = Path(tempfile.mkdtemp(prefix=SNAPSHOT_DIR_PREFIX))
    with _ACTIVE_SNAPSHOT_LOCK:
        _ACTIVE_SNAPSHOT_DIRS.add(root)
    try:
        files: dict[str, str | bytes] = {str(rel): content for rel, content in (snapshot.files or {}).items()}
        entry = snapshot_entry_name(snapshot)
        if not files:
            files = {entry: snapshot.source}
        else:
            files.setdefault(entry, snapshot.source)
        for relative, content in files.items():
            safe = _safe_relative(relative)
            if safe is None:
                continue
            target = root / safe
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, (bytes, bytearray)):
                target.write_bytes(bytes(content))
            else:
                target.write_text(str(content), encoding="utf-8")
    except Exception:  # noqa: BLE001 物化失败必须清理半成品临时目录后上抛
        cleanup_snapshot_dir(root)
        raise
    return root


def snapshot_entry_path(snapshot: ModuleSnapshot, root: Path) -> Path:
    """快照临时目录中的入口文件路径。"""

    safe = _safe_relative(snapshot_entry_name(snapshot))
    if safe is None:
        safe = Path(snapshot.module_file.name or "plugin.py")
    return root / safe


def cleanup_snapshot_dir(path: Path | None) -> None:
    """尽力清理快照临时目录（幂等；异常隔离，不阻塞生命周期主流程）。"""

    if path is None:
        return
    with _ACTIVE_SNAPSHOT_LOCK:
        _ACTIVE_SNAPSHOT_DIRS.discard(Path(path))
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:  # noqa: BLE001 快照目录清理故障隔离：不得影响状态迁移
        logger.warning("清理插件快照临时目录失败：%s", path)
