#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件历史版本目录：安装 / 升级 / 回滚时保留上一版本，供一键回滚。

历史目录位于 ``<root>/.history/<package_id>/<时间戳>-<版本号>/``（隐藏目录，
``_discover_locked`` 与 ``snapshot_root`` 均跳过点号开头的条目，不会被扫描为插件
或触发轮询变化）。每次替换保留最近 :data:`HISTORY_KEEP` 份，清理更早的条目；
目录名以 UTC 时间戳前缀保证字典序即时间序，回滚时取字典序最大的条目。
"""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

#: 历史版本根目录名（位于运行时插件根目录下，点号开头避免被扫描）
HISTORY_DIR_NAME = ".history"
#: 每个插件保留的历史版本份数
HISTORY_KEEP = 2


def history_dir(root: Path, package_id: str) -> Path:
    """单个插件的历史版本根目录 ``<root>/.history/<package_id>``。"""

    return Path(root) / HISTORY_DIR_NAME / package_id


def history_entries(root: Path, package_id: str) -> list[Path]:
    """按时间倒序返回历史版本目录（最新在前；忽略符号链接与非目录）。"""

    base = history_dir(root, package_id)
    if not base.is_dir():
        return []
    try:
        entries = [item for item in base.iterdir() if item.is_dir() and not item.is_symlink()]
    except OSError:
        return []
    return sorted(entries, key=lambda item: item.name, reverse=True)


def latest_history(root: Path, package_id: str) -> Path | None:
    """返回最近一份历史版本目录；无历史时返回 ``None``。"""

    entries = history_entries(root, package_id)
    return entries[0] if entries else None


def prune_history(root: Path, package_id: str, keep: int = HISTORY_KEEP) -> None:
    """只保留最近 ``keep`` 份历史版本，更早的条目直接清理（失败忽略）。"""

    for stale in history_entries(root, package_id)[max(0, keep) :]:
        shutil.rmtree(stale, ignore_errors=True)


def _entry_name(version: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    return f"{stamp}-{version or 'unknown'}"


def archive_target(root: Path, target_dir: Path, package_id: str, version: str) -> Path | None:
    """把现有插件目录移入历史目录并返回历史路径；目标不存在返回 ``None``。

    目录名冲突（同微秒重复替换）时追加序号后缀；移动失败抛出 ``OSError``，由调用方
    恢复 / 转问题码。
    """

    if not target_dir.exists():
        return None
    base = history_dir(root, package_id)
    base.mkdir(parents=True, exist_ok=True)
    name = _entry_name(version)
    destination = base / name
    suffix = 1
    while destination.exists():
        destination = base / f"{name}-{suffix}"
        suffix += 1
    os.replace(target_dir, destination)
    return destination
