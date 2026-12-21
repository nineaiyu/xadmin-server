#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""system 应用 WebSocket 路由（server/asgi.py 经 collect_app_ws_urls 自动收集）。

任务日志推送路由已随 task 域拆分迁往 task/routing.py；运维监控 WS 通道由 ops_monitor 包提供，
仅在 ops_monitor 包启用时挂载（PACKAGE_DISABLE 摘除 ops_monitor 时不注册 ws/system/monitor）。
"""

from django.urls import re_path

from common.core.package.availability import is_package_enabled

urlpatterns = []

if is_package_enabled("ops_monitor"):
    from ops_monitor.ws import MonitorNotify

    urlpatterns.append(re_path(r"ws/system/monitor/$", MonitorNotify.as_asgi()))
