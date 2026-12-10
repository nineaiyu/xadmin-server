#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""demo 示例 app 的功能模块声明（官方示例：图书管理）。

随 app 安装自动纳入模块清单（`python manage.py modules`）；optional 等级
在 standard / core 发行预设下默认关闭，企业交付不额外暴露示例入口。

特殊之处：示例菜单/权限点由 ``seed_demo_book`` 在运行期以固定 pk 段创建
（不在种子 JSON），因此无法纳入「声明菜单必须存在于种子」的内置守护；
模块过滤按菜单 name 在查询期生效，停用后整棵示例子树（含运行期权限点）
同样从路由与鉴权结果中隐藏（守护见 tests/unit/common/test_modules.py）。

路由前缀未显式声明，按 ``demo/config.py::URLPATTERNS`` 推导（``^/api/demo/``）。
"""

from common.core.modules import ModuleSpec

MODULES = (
    ModuleSpec(
        id="demo",
        label="官方示例（图书管理）",
        level="optional",
        menus=("DemoBook",),
        note=(
            "演示数据与「示例-自动下架书籍」周期任务条目需用 seed_demo_clean 清理；"
            "模块停用只隐藏页面、接口与菜单，不删除数据"
        ),
    ),
)
