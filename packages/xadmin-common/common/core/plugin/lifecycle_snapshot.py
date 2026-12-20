#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件源码快照（热切换回滚用）.

热重载 / 热更新切换前把旧版本**全量插件文件**（入口模块、插件根/包目录内全部 ``.py``
与其他常规资源文件：清单、配置、模板、词条 JSON 等）固化为 :class:`ModuleSnapshot`；
回滚时把快照物化到独立临时目录，再按入口相对路径加载全新 generation 模块，使入口
模块对同目录辅助模块的相对导入 / 绝对导入都解析到快照内容而不是已覆盖 / 改坏的磁盘
文件，资源文件也按快照内容恢复（子进程模式 worker 以快照目录为 cwd / 插件根）。

采集口径（跳过规则）：

- 仅收集插件根下常规文件，保留相对 posix 路径；符号链接不跟随、不采集；
- 跳过 ``__pycache__`` / ``node_modules`` / 隐藏目录与隐藏文件 / 快照临时目录
  （``xadmin_plugin_snapshot_*``），跳过 ``.pyc`` / ``.pyo`` 字节码缓存；
- 单文件超过 ``_MAX_SNAPSHOT_FILE_BYTES``、总数超过 ``_MAX_SNAPSHOT_FILES`` 或总字节
  超过 ``_MAX_SNAPSHOT_TOTAL_BYTES`` 的文件被跳过：逐条记 warning 日志并在
  :class:`ModuleSnapshot` 的 ``skipped`` 映射记录（相对路径 -> 跳过原因），便于回滚
  后诊断旧版本缺失的资源；
- ``.py`` 源码保留 ``str``（保持既有字符串接口兼容，非法 UTF-8 时退回 ``bytes``），
  其他资源文件以原始 ``bytes`` 保存；物化时按类型写回字节或 UTF-8 文本。

快照临时目录在后续成功热切换或卸载时由加载器 / 运行时清理。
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
    SNAPSHOT_DIR_PREFIX,
    materialize_snapshot,
    snapshot_entry_path,
)
from common.utils import get_logger

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord

logger = get_logger(__name__)

#: 快照忽略的目录名
_IGNORED_DIRS = frozenset({"__pycache__", "node_modules"})
#: 快照忽略的文件后缀（字节码缓存）
_IGNORED_SUFFIXES = (".pyc", ".pyo")
#: 快照单个文件大小上限（字节）
_MAX_SNAPSHOT_FILE_BYTES = 2 * 1024 * 1024
#: 快照全部文件总大小上限（字节）
_MAX_SNAPSHOT_TOTAL_BYTES = 16 * 1024 * 1024
#: 快照文件数量上限
_MAX_SNAPSHOT_FILES = 1000


@dataclass(frozen=True)
class ModuleSnapshot:
    """旧版本插件文件快照（入口 + 插件根全部常规文件；可在回滚时重建隔离目录与模块）。"""

    package_id: str
    source: str
    module_file: Path
    files: Mapping[str, str | bytes] = field(default_factory=dict)
    entry: str = ""
    root: Path | None = None
    skipped: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.module_file, Path):
            object.__setattr__(self, "module_file", Path(self.module_file))
        if self.root is not None and not isinstance(self.root, Path):
            object.__setattr__(self, "root", Path(self.root))
        object.__setattr__(self, "files", MappingProxyType(dict(self.files or {})))
        object.__setattr__(self, "skipped", MappingProxyType(dict(self.skipped or {})))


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


def _skip_dir(name: str) -> bool:
    return name in _IGNORED_DIRS or name.startswith(".") or name.startswith(SNAPSHOT_DIR_PREFIX)


def _skip_file(name: str) -> bool:
    return name.startswith(".") or name.endswith(_IGNORED_SUFFIXES)


def _read_snapshot_file(path: Path) -> str | bytes | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if path.suffix == ".py":
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw
    return raw


def _record_skipped(skipped: dict[str, str], relative: str, reason: str) -> None:
    skipped[relative] = reason
    logger.warning("插件快照跳过文件 %s：%s", relative, reason)


def _collect_files(base: Path) -> tuple[dict[str, str | bytes], dict[str, str]]:
    files: dict[str, str | bytes] = {}
    skipped: dict[str, str] = {}
    total_bytes = 0
    for current, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(name for name in dirnames if not _skip_dir(name))
        for filename in sorted(filenames):
            if _skip_file(filename):
                continue
            path = Path(current) / filename
            try:
                relative = path.relative_to(base).as_posix()
                size = path.stat().st_size
            except (OSError, ValueError):
                continue
            if len(files) >= _MAX_SNAPSHOT_FILES:
                _record_skipped(skipped, relative, "file_count_exceeded")
                continue
            if size > _MAX_SNAPSHOT_FILE_BYTES:
                _record_skipped(skipped, relative, "file_too_large")
                continue
            if total_bytes + size > _MAX_SNAPSHOT_TOTAL_BYTES:
                _record_skipped(skipped, relative, "total_bytes_exceeded")
                continue
            content = _read_snapshot_file(path)
            if content is None:
                continue
            files[relative] = content
            total_bytes += size
    return files, skipped


def collect_plugin_files(root: Path) -> dict[str, str | bytes]:
    """收集插件根目录下全部常规文件（相对 posix 路径 -> 文本或字节；跳过隐藏 / 缓存 / 超限文件）."""

    base = Path(root)
    if not base.is_dir():
        return {}
    files, _skipped = _collect_files(base)
    return files


def collect_plugin_sources(root: Path) -> dict[str, str]:
    """收集插件根目录下全部 ``.py`` 源码（相对 posix 路径 -> 源码；兼容既有调用）。"""

    files = collect_plugin_files(root)
    return {relative: value for relative, value in files.items() if relative.endswith(".py") and isinstance(value, str)}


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
    """捕获插件全量文件快照（入口源码优先取内存保留值；其他文件取自磁盘当前态）。"""

    if not entry_file:
        return None
    base = Path(root) if root else entry_file.parent
    entry_rel = _entry_relative(base, entry_file)
    source = entry_source if entry_source is not None else _read_text(entry_file)
    if not source:
        return None
    files, skipped = _collect_files(base)
    files[entry_rel] = source
    skipped.pop(entry_rel, None)  # 入口源码由内存保留值写入，不属于被跳过文件
    return ModuleSnapshot(
        package_id=package_id,
        source=source,
        module_file=entry_file,
        files=files,
        entry=entry_rel,
        root=base,
        skipped=skipped,
    )


def capture_record_sources(
    descriptor: PluginDescriptor,
    module_file: Path | None,
    module: types.ModuleType | None = None,
) -> ModuleSnapshot | None:
    """在模块装载成功后固化当前版本快照（入口源码优先取模块保留文本）。"""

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
    """捕获当前记录中旧版本的快照；无运行时模块且无入口 / 源码时返回 ``None``。"""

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
