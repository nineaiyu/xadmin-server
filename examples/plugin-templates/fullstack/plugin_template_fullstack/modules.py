#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块声明（二开扩展点）：包内提供 ``MODULES`` 元组即随安装自动进入模块清单。

发现路径：``common/core/modules/registry.py::discovered_modules`` 遍历已安装 app 的
``{app}.modules``，读取模块级 ``MODULES``；导入失败只告警跳过（扩展点故障不拖垮内核启动）。

声明进入清单后与内置模块同待遇：发行预设（core / standard / full）按 ``level``
决定默认开关；六层裁剪（请求 404 / WS 4404 / 菜单权限点隐藏 / 任务跳过 / 种子过滤 /
缓存失效）统一生效；``depends`` 未满足时启动期 fail-fast。
"""

from common.plugin_sdk import OPTIONAL, ModuleSpec

MODULES = (
    ModuleSpec(
        "plugin_template_fullstack",
        "Plugin Template Fullstack",
        OPTIONAL,
        # 菜单根 name（与 seeds/menu.json 的页面菜单 name 一致）：覆盖其全部后代菜单与权限点
        menus=("PluginTemplateFullstack",),
        note="Plugin Template Fullstack 插件（optional：仅 full 预设默认开启）",
    ),
)
