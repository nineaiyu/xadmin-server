#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运维监控路由注册：视图实现位于本包，路由挂载在 system router 的 monitor 前缀下。

调用方只传自己的 router，path / basename 保持与原注册一致。
"""

from typing import Any

from ops_monitor.views import MonitorViewSet


def register_system(router: Any) -> None:
    """在 system router 上注册运维监控视图。"""
    router.register("monitor", MonitorViewSet, basename="monitor")
