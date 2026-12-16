#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""消息通知域对外契约门面（``notifications.contracts``）。

跨 app 消费通知渠道扩展点（消息基类 / 系统消息模型 / 渠道后端常量与注册函数）
统一经此导入；实现落在 ``notifications.services``。本模块只做 PEP 562 惰性同源
再导出（对象 ``is`` 恒等，不复制实现）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "BACKEND",  # noqa: F822
    "SystemMessage",  # noqa: F822
    "SystemMsgSubscription",  # noqa: F822
    "UserMessage",  # noqa: F822
    "register_message",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块
_LAZY_EXPORTS = {
    "BACKEND": "notifications.services",
    "SystemMessage": "notifications.services",
    "SystemMsgSubscription": "notifications.services",
    "UserMessage": "notifications.services",
    "register_message": "notifications.services",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from notifications.services import BACKEND as BACKEND  # noqa: F401
    from notifications.services import SystemMessage as SystemMessage  # noqa: F401
    from notifications.services import SystemMsgSubscription as SystemMsgSubscription  # noqa: F401
    from notifications.services import UserMessage as UserMessage  # noqa: F401
    from notifications.services import register_message as register_message  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
