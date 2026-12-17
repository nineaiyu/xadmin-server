#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件入口模块源码快照（热切换回滚用）.

热重载 / 热更新切换前把旧版本入口模块的源码文本固化成 :class:`ModuleSnapshot`；
回滚时用快照源码 ``compile + exec`` 生成**全新 generation 模块**（独立模块名、全新模块级
状态），不再把内存中的旧模块对象重新装配进运行态。快照只覆盖入口模块本身（``plugin.py``
或显式入口），入口模块相对导入的同目录辅助文件不纳入快照。
"""

from __future__ import annotations

import inspect
import types
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from common.core.plugin.lifecycle_loader import MODULE_SOURCE_ATTR, load_plugin_module

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_models import PluginRecord


@dataclass(frozen=True)
class ModuleSnapshot:
    """旧入口模块的源码快照（可在回滚时重建为全新 generation 模块）。"""

    package_id: str
    source: str
    module_file: Path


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


def capture_module_snapshot(record: PluginRecord) -> ModuleSnapshot | None:
    """捕获当前记录中旧入口模块的源码快照；无进程内模块或源码不可得时返回 ``None``。"""
    module = record.module
    if module is None:
        return None
    module_file = record.module_file
    if module_file is None and record.status.module_path:
        module_file = Path(record.status.module_path)
    if module_file is None:
        return None
    source = _module_source(module, module_file)
    if not source:
        return None
    return ModuleSnapshot(package_id=record.descriptor.package_id, source=source, module_file=module_file)


def load_snapshot_module(snapshot: ModuleSnapshot, generation: int) -> types.ModuleType:
    """按源码快照编译执行出全新的 generation 模块（不共享旧模块对象与状态）。"""
    return load_plugin_module(
        snapshot.module_file,
        snapshot.package_id,
        generation,
        source=snapshot.source,
    )
