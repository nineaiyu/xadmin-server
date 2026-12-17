#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件路由表（骨架为空：视图就绪后在此登记）。

路由由 ``config.py::URLPATTERNS`` 经宿主总路由自动注入；路径前缀 ``api/<插件 id>/``
同时是模块裁剪的拦截面。登记写法与 ``examples/plugins/xadmin-demo-plugin`` 一致：
``router = SimpleRouter(False)`` + ``router.register("<资源>", <ViewSet>, basename="...")``。
"""

from typing import Any

urlpatterns: list[Any] = []
