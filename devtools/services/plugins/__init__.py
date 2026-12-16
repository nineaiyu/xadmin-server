#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""二开插件脚手架服务（``manage.py plugin_create`` 的实现层）。

- :mod:`devtools.services.plugins.request`：命名归一与请求数据结构；
- :mod:`devtools.services.plugins.rendering`：模板占位符上下文与文本渲染；
- :mod:`devtools.services.plugins.scaffold`：产物清单（后端包 / 种子 / 前端页）与落盘；
- :mod:`devtools.services.plugins.templates_backend`：后端包模板（pyproject / 包模块 / 迁移 / 测试 / README）；
- :mod:`devtools.services.plugins.templates_frontend`：前端扩展页模板（index.vue / api.ts / hook.tsx）。
"""
