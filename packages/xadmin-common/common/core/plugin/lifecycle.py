#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件生命周期公共入口（状态机 / 运行时管理器 / 全局单例）.

模块职责拆分：

- ``lifecycle_errors``：状态枚举、迁移表与异常类型；
- ``lifecycle_models``：``PluginDescriptor`` / ``PluginStatus`` 与状态序列化；
- ``lifecycle_loader``：插件入口模块发现、动态导入、卸载与回调读取；
- ``lifecycle_runtime``：``PluginRuntimeManager``（注册 / 加载 / 启用 / 禁用 / 卸载 /
  热重载 / 热更新 / 健康快照 / 生命周期观测）；
- 本模块对外统一再导出，并提供进程级默认管理器 ``get_plugin_manager`` /
  ``set_default_plugin_manager`` / ``reset_default_plugin_manager`` /
  ``reset_plugin_manager``：托管宿主单例创建后登记其管理器为进程默认，
  使 SDK 与托管宿主共享同一严格策略实例；直接构造的临时管理器保持独立。
"""

from __future__ import annotations

import threading

from common.core.plugin.lifecycle_errors import (
    PLUGIN_STATE_TRANSITIONS as PLUGIN_STATE_TRANSITIONS,
)
from common.core.plugin.lifecycle_errors import (
    InvalidPluginTransitionError as InvalidPluginTransitionError,
)
from common.core.plugin.lifecycle_errors import (
    PluginLifecycleError as PluginLifecycleError,
)
from common.core.plugin.lifecycle_errors import (
    PluginLoadError as PluginLoadError,
)
from common.core.plugin.lifecycle_errors import (
    PluginNotFoundError as PluginNotFoundError,
)
from common.core.plugin.lifecycle_errors import (
    PluginRegistrationError as PluginRegistrationError,
)
from common.core.plugin.lifecycle_errors import (
    PluginState as PluginState,
)
from common.core.plugin.lifecycle_errors import (
    PluginValidationError as PluginValidationError,
)
from common.core.plugin.lifecycle_errors import (
    can_transition as can_transition,
)
from common.core.plugin.lifecycle_errors import (
    ensure_transition as ensure_transition,
)
from common.core.plugin.lifecycle_loader import (
    PLUGIN_MODULE_FILENAME as PLUGIN_MODULE_FILENAME,
)
from common.core.plugin.lifecycle_models import (
    PluginDescriptor as PluginDescriptor,
)
from common.core.plugin.lifecycle_models import (
    PluginStatus as PluginStatus,
)
from common.core.plugin.lifecycle_runtime import (
    LIFECYCLE_EVENT_NAME as LIFECYCLE_EVENT_NAME,
)
from common.core.plugin.lifecycle_runtime import (
    PluginRuntimeManager as PluginRuntimeManager,
)

__all__ = [
    "LIFECYCLE_EVENT_NAME",
    "PLUGIN_MODULE_FILENAME",
    "PLUGIN_STATE_TRANSITIONS",
    "InvalidPluginTransitionError",
    "PluginDescriptor",
    "PluginLifecycleError",
    "PluginLoadError",
    "PluginNotFoundError",
    "PluginRegistrationError",
    "PluginRuntimeManager",
    "PluginState",
    "PluginStatus",
    "PluginValidationError",
    "can_transition",
    "ensure_transition",
    "get_plugin_manager",
    "reset_default_plugin_manager",
    "reset_plugin_manager",
    "set_default_plugin_manager",
]

_MANAGER_LOCK = threading.RLock()
_MANAGER: PluginRuntimeManager | None = None


def get_plugin_manager() -> PluginRuntimeManager:
    """获取进程级默认插件运行时管理器（已登记则返回该实例，否则懒创建）。"""
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = PluginRuntimeManager()
        return _MANAGER


def set_default_plugin_manager(manager: PluginRuntimeManager | None) -> None:
    """登记进程级默认插件管理器（``None`` 清除；线程安全、幂等）。

    托管宿主单例创建后把其管理器登记为默认，使 SDK ``get_plugin_manager()`` 与
    托管宿主使用同一严格策略 / 生命周期状态实例。
    """
    global _MANAGER
    with _MANAGER_LOCK:
        _MANAGER = manager


def reset_default_plugin_manager(manager: PluginRuntimeManager | None = None) -> None:
    """清除进程级默认管理器（传入 ``manager`` 时仅当其仍为当前默认才清除；幂等）。"""
    global _MANAGER
    with _MANAGER_LOCK:
        if manager is None or _MANAGER is manager:
            _MANAGER = None


def reset_plugin_manager() -> None:
    """丢弃进程级默认插件运行时管理器（测试隔离用；幂等）。"""
    reset_default_plugin_manager()
