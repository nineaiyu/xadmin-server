#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""身份域 WebSocket 路由：内核全局通知通道（ws/message）。"""

from django.urls import re_path

from identity.ws import notify

app_name = "identity"

urlpatterns = [
    # 全站通知推送 / 登录日志 / 会话登记通道（内核通道：message 包摘除后仍由 identity 提供）
    re_path(r"ws/message/(?P<group_name>[\w+|\-?]+)+/(?P<username>\w+)$", notify.MessageNotify.as_asgi()),
]
