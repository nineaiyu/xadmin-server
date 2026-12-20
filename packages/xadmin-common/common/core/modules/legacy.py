#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""legacy ``{app}/modules.py`` 声明的兼容告警（每 app 只提示一次）。

迁移目标是 ``{app}/xadmin.json`` 的 ``modules`` 字段；legacy 通道仅兼容保留。
"""

from common.core.package.manifest import MANIFEST_FILENAME
from common.utils import get_logger

logger = get_logger(__name__)

_warned: set[str] = set()


def warn_legacy_once(app_name: str, module_path: str) -> None:
    """legacy ``modules.py`` 声明首次发现时告警一次，提示迁移到清单 ``modules`` 字段。"""

    if app_name in _warned:
        return
    _warned.add(app_name)
    logger.warning(
        "DEPRECATION: %s 仍使用 legacy {app}/modules.py::MODULES 声明模块，请迁移到 {app}/%s 的 modules 字段",
        module_path,
        MANIFEST_FILENAME,
    )


def warn_ignored_once(app_name: str) -> None:
    """app 同时存在 ``xadmin.json`` 与 legacy ``modules.py`` 时告警一次（清单优先）。"""

    key = f"ignored:{app_name}"
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(
        "DEPRECATION: %s 同时存在 %s 与 legacy modules.py，已忽略 modules.py 并优先使用清单",
        app_name,
        MANIFEST_FILENAME,
    )


def clear_legacy_warnings() -> None:
    """清空告警标记（模块状态重置 / 测试隔离用）。"""

    _warned.clear()
