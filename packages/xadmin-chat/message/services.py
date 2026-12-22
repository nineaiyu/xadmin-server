#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""
message app 对外服务契约层。

其他 app 需要使用 message 的业务能力时，只允许从本模块导入，
禁止直接 import message.ws.utils 等内部实现，避免 app 间横向依赖扩散。
"""

from common.core.ws.presence import (
    batch_send_logout_msg,
    get_online_info,
    get_online_users,
    get_online_users_layers,
    push_messages,
    send_logout_msg,
)

__all__ = [
    "send_logout_msg",
    "batch_send_logout_msg",
    "get_online_users_layers",
    "get_online_info",
    "get_online_users",
    "push_messages",
]
