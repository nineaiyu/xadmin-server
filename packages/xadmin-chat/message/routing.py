#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : routing
# author : ly_13
# date : 6/2/2023

from django.urls import re_path

from .ws import consumers

app_name = "message"

urlpatterns = [
    # 聊天室专用通道：公共广播 + 私聊/AI 定向 + 未读推送，不登记会话。
    # 全局通知通道 ws/message/<group>/<username> 归属身份域内核（identity/routing.py），
    # 摘除 message 包后仍由 identity 提供。
    re_path(r"ws/chat/$", consumers.ChatNotify.as_asgi()),
]
