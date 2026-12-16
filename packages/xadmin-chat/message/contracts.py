#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""聊天室域对外契约门面（``message.contracts``）。

跨 app 消费在线状态与登出通知能力统一经此导入；实现落在 ``message.services``。
本模块只做 PEP 562 惰性同源再导出（对象 ``is`` 恒等，不复制实现）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "batch_send_logout_msg",  # noqa: F822
    "get_online_info",  # noqa: F822
    "get_online_users_layers",  # noqa: F822
    "send_logout_msg",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块
_LAZY_EXPORTS = {
    "batch_send_logout_msg": "message.services",
    "get_online_info": "message.services",
    "get_online_users_layers": "message.services",
    "send_logout_msg": "message.services",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from message.services import batch_send_logout_msg as batch_send_logout_msg  # noqa: F401
    from message.services import get_online_info as get_online_info  # noqa: F401
    from message.services import get_online_users_layers as get_online_users_layers  # noqa: F401
    from message.services import send_logout_msg as send_logout_msg  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
