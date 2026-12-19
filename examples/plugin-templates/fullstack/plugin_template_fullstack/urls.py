#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件路由表：由 ``config.py::URLPATTERNS`` 经宿主总路由自动注入。

路径前缀 ``api/<插件 id>/`` 与内核一致，同时是模块裁剪的拦截面
（``xadmin.json`` 的 ``modules`` 未声明 ``routes`` 时按 ``URLPATTERNS`` 前缀推导）。
"""

from rest_framework.routers import SimpleRouter

from plugin_template_fullstack.views import PluginNoteViewSet

app_name = "plugin_template_fullstack"

router = SimpleRouter(False)  # False：去掉 URL 末尾斜线（与内核既有路由同口径）
router.register("note", PluginNoteViewSet, basename="plugin-note")

urlpatterns = [*router.urls]
