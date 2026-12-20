#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""兼容再导出：全局通知通道实现已归属身份域内核（``identity.ws.notify``）。

``ws/message/<group>/<username>`` 是全站通知推送 / 登录日志 / 会话登记的内核通道，
与聊天室无关；实现与路由迁至 identity（核心 app）后，message 包可独立摘除。
本模块保留旧导入路径（``message.ws.notify``），新代码请直接使用 ``identity.ws.notify``。
"""

from identity.ws.notify import MessageNotify as MessageNotify
from identity.ws.notify import notify_at_user_msg as notify_at_user_msg

__all__ = ("MessageNotify", "notify_at_user_msg")
