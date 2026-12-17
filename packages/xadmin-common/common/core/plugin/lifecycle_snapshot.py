#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件源码快照（热切换回滚用）.

热重载 / 热更新切换前把旧版本**全量插件 Python 源码**（入口模块 + 插件根/包目录内
全部 ``.py``，排除 ``__pycache__`` 与隐藏目录）固化为 :class:`ModuleSnapshot`；
回滚时把快照物化到独立临时目录，再按入口相对路径加载全新 generation 模块，使入口
模块对同目录辅助模块的相对导入 / 绝对导入都解析到快照内容而不是已覆盖 / 改坏的磁盘
文件。快照临时目录在后续成功热切换或卸载时由加载器 / 运行时清理。
"""

from __future__ import annotations

import inspect
import os
import types
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from common.core.plugin.lifecycle_loader import (
    MODULE_SNAPSHOT_DIR_ATTR,
    MODULE_SOURCE_ATTR,
    load_plugin_module,
)
from common.core.plugin.lifecycle_snapshot_store import (
    materialize_snapshot,
    snapshot_entry_path,
)

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord

#: 快照忽略的目录名
_IGNORED_DIRS = frozenset({"__pycache__"})


@dataclass(frozen=True)
class ModuleSnapshot:
    """旧版本插件源码快照（入口 + 同目录辅助模块；可在回滚时重建全新 generation 模块）。"""

    package_id: str
    source: str
    module_file: Path
    files: Mapping[str, str] = field(default_factory=dict)
    entry: str = ""
    root: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.module_file, Path):
            object.__setattr__(self, "module_file", Path(self.module_file))
        if self.root is not None and not isinstance(self.root, Path):
            object.__setattr__(self, "root", Path(self.root))
        object.__setattr__(self, "files", MappingProxyType(dict(self.files or {})))


def _module_source(module: types.ModuleType, module_file: Path) -> str:
    retained = getattr(module, MODULE_SOURCE_ATTR, "")
    if isinstance(retained, str) and retained:
        return retained
    try:
        inspected = inspect.getsource(module)
    except (OSError, TypeError):
        inspected = ""
    if inspected:
        return inspected
    try:
        return module_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def collect_plugin_sources(root: Path) -> dict[str, str]:
    """收集插件根目录下全部 ``.py`` 源码（相对 posix 路径 -> 源码；跳过隐藏目录与缓存目录）。"""

    base = Path(root)
    if not base.is_dir():
        return {}
    files: dict[str, str] = {}
    for current, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(name for name in dirnames if name not in _IGNORED_DIRS and not name.startswith("."))
        for filename in sorted(filenames):
            if filename.startswith(".") or not filename.endswith(".py"):
                continue
            path = Path(current) / filename
            try:
                relative = path.relative_to(base).as_posix()
            except ValueError:
                continue
            files[relative] = _read_text(path)
    return files


def _entry_relative(root: Path, entry_file: Path) -> str:
    try:
        return entry_file.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return entry_file.name


def capture_plugin_snapshot(
    package_id: str,
    root: Path,
    entry_file: Path,
    *,
    entry_source: str | None = None,
) -> ModuleSnapshot | None:
    """捕获插件全量源码快照（入口源码优先取内存保留值；辅助模块取自磁盘当前态）。"""

    if not entry_file:
        return None
    base = Path(root) if root else entry_file.parent
    entry_rel = _entry_relative(base, entry_file)
    source = entry_source if entry_source is not None else _read_text(entry_file)
    if not source:
        return None
    files = collect_plugin_sources(base)
    files[entry_rel] = source
    return ModuleSnapshot(
        package_id=package_id,
        source=source,
        module_file=entry_file,
        files=files,
        entry=entry_rel,
        root=base,
    )


def capture_record_sources(
    descriptor: PluginDescriptor,
    module_file: Path | None,
    module: types.ModuleType | None = None,
) -> ModuleSnapshot | None:
    """在模块装载成功后固化当前版本源码快照（入口源码优先取模块保留文本）。"""

    if module_file is None:
        return None
    entry_source = _module_source(module, module_file) if module is not None else _read_text(module_file)
    root = descriptor.path if getattr(descriptor, "path", None) else module_file.parent
    return capture_plugin_snapshot(
        descriptor.package_id,
        Path(root),
        Path(module_file),
        entry_source=entry_source,
    )


def capture_module_snapshot(record: PluginRecord) -> ModuleSnapshot | None:
    """捕获当前记录中旧版本的源码快照；无运行时模块且无入口 / 源码时返回 ``None``。"""

    retained = getattr(record, "source_snapshot", None)
    if isinstance(retained, ModuleSnapshot):
        return retained
    module = record.module
    module_file = record.module_file
    if module_file is None and record.status.module_path:
        module_file = Path(record.status.module_path)
    if module_file is None:
        return None
    if module is None and not Path(module_file).is_file():
        return None
    source = _module_source(module, module_file) if module is not None else _read_text(module_file)
    if not source:
        return None
    root = record.descriptor.path if record.descriptor.path else module_file.parent
    return capture_plugin_snapshot(
        record.descriptor.package_id,
        Path(root),
        module_file,
        entry_source=source,
    )


def load_snapshot_module(snapshot: ModuleSnapshot, generation: int) -> types.ModuleType:
    """物化快照到临时目录并按入口相对路径加载全新 generation 模块（同目录辅助模块同源）。"""

    root = materialize_snapshot(snapshot)
    entry = snapshot_entry_path(snapshot, root)
    try:
        module = load_plugin_module(
            entry,
            snapshot.package_id,
            generation,
            source=snapshot.source,
            plugin_root=root,
        )
    except Exception:  # noqa: BLE001 快照加载失败清理临时目录后原样上抛
        from common.core.plugin.lifecycle_snapshot_store import cleanup_snapshot_dir

        cleanup_snapshot_dir(root)
        raise
    setattr(module, MODULE_SNAPSHOT_DIR_ATTR, str(root))
    return module
