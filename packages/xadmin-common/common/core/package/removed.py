#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""已卸载插件墓碑（tombstone）登记：卸载保留数据后的定位与迁移记录归类。

``xadmin package remove`` 只解除宿主注册、默认保留表与数据（包数据保留语义）：
- 宿主持久化插件目录 ``<PROJECT_DIR>/plugins/.removed/<package_id>/`` 保留包源码或
  清单副本 + ``tombstone.json``，供 ``xadmin package purge`` 回退定位该包并加载其
  模型（dry-run 统计 / 备份 / 删除），以及 ``upgrade_check`` 识别已卸载插件遗留的
  迁移记录（不误判为旧链游离记录阻断升级）；
- 清单与元数据均为只读轻量登记，不触碰数据库，也不代表包仍处于安装/注册态。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common.settings_contract import kernel_required_setting
from common.utils import get_logger

from .manifest import MANIFEST_FILENAME, PackageManifestError, load_package_manifest

logger = get_logger(__name__)

#: 墓碑根目录名（位于持久化插件目录下；以点号开头，不会被 PYTHONPATH 当作可导入包）
REMOVED_DIR_NAME = ".removed"
#: 墓碑元数据文件名
TOMBSTONE_FILENAME = "tombstone.json"


@dataclass(frozen=True)
class RemovedPackage:
    """一个已卸载插件的墓碑记录。"""

    package_id: str
    version: str
    apps: tuple[str, ...]
    manifest_path: Path
    code_root: Path
    removed_at: str = ""


def plugins_root() -> Path:
    """宿主持久化插件目录（``<PROJECT_DIR>/plugins``）。"""

    return Path(str(kernel_required_setting("PROJECT_DIR"))) / "plugins"


def removed_root() -> Path:
    """墓碑登记根目录（``<PROJECT_DIR>/plugins/.removed``）。"""

    return plugins_root() / REMOVED_DIR_NAME


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _string_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item) for item in value if str(item).strip())


def _load_tombstone_dir(directory: Path) -> RemovedPackage | None:
    manifest_file = directory / MANIFEST_FILENAME
    meta = _read_json_object(directory / TOMBSTONE_FILENAME) or {}
    package_id = str(meta.get("package_id") or "").strip()
    version = str(meta.get("version") or "").strip()
    apps = _string_tuple(meta.get("apps"))
    if not apps and manifest_file.is_file():
        try:
            manifest = load_package_manifest(manifest_file)
        except PackageManifestError as exc:
            logger.warning("墓碑清单 %s 加载失败，已跳过：%s", manifest_file, exc)
            return None
        package_id = package_id or manifest.id
        version = version or manifest.version
        apps = tuple(manifest.backend.apps)
    if not package_id or not (manifest_file.is_file() or meta.get("manifest_path")):
        return None
    manifest_path = manifest_file if manifest_file.is_file() else Path(str(meta.get("manifest_path")))
    code_raw = str(meta.get("code_root") or directory)
    return RemovedPackage(
        package_id=package_id,
        version=version,
        apps=apps,
        manifest_path=manifest_path,
        code_root=Path(code_raw),
        removed_at=str(meta.get("removed_at") or ""),
    )


def iter_removed_packages() -> list[RemovedPackage]:
    """列出全部墓碑记录（目录不存在 / 条目损坏时跳过，只读）。"""

    root = removed_root()
    if not root.is_dir():
        return []
    records: list[RemovedPackage] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        record = _load_tombstone_dir(entry)
        if record is not None:
            records.append(record)
    return records


def find_removed_package(identifier: str) -> RemovedPackage | None:
    """按 package id 或 app label 定位墓碑记录。"""

    key = str(identifier or "").strip()
    if not key:
        return None
    for record in iter_removed_packages():
        if record.package_id == key or key in record.apps:
            return record
    return None


def removed_package_apps() -> set[str]:
    """全部已卸载墓碑记录声明的 app label 集合（供迁移账本归类）。"""

    return {app for record in iter_removed_packages() for app in record.apps}


def record_removed_package(
    *,
    package_id: str,
    version: str,
    apps: tuple[str, ...],
    manifest_file: str | Path,
    code_root: str | Path,
) -> Path | None:
    """在持久化插件目录写入墓碑登记（插件目录不存在时跳过，不凭空建目录）。

    返回墓碑目录路径；不可写时返回 None（卸载本身不因墓碑写入失败而失败）。
    """

    root = plugins_root()
    if not root.is_dir():
        return None
    source = Path(manifest_file)
    if not source.is_file():
        return None
    target = removed_root() / package_id
    try:
        target.mkdir(parents=True, exist_ok=True)
        destination = target / MANIFEST_FILENAME
        if source.resolve() != destination.resolve():
            shutil.copyfile(source, destination)
        meta = {
            "package_id": package_id,
            "version": version,
            "apps": list(apps),
            "manifest_path": str(destination),
            "code_root": str(Path(code_root)),
            "removed_at": datetime.now(UTC).isoformat(),
        }
        (target / TOMBSTONE_FILENAME).write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("写入已卸载插件墓碑失败（package=%s）：%s", package_id, exc)
        return None
    return target
