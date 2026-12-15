#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单权限点批量生成内核（菜单页「自动添加API权限」的构建/落库/预览）。

与 ``apply.py`` 的分工：apply 消费扫描产物（``PlanItem``，命令行同步链），
本模块消费视图声明的权限清单（``get_view_permissions`` 形态，菜单页交互链）。
预览与执行共用 ``build_permission_items``，保证「所见即所得」。

实现按职责分文件：构造与预览载荷在 :mod:`generate_plan`，落库与模型关联同步在
:mod:`generate_apply`；本模块保留全部公开函数的再导出，既有导入路径不变。
"""

from .generate_apply import _create_permission_items as _create_permission_items
from .generate_apply import _update_permission_items as _update_permission_items
from .generate_apply import save_permission_items as save_permission_items
from .generate_apply import sync_permission_models as sync_permission_models
from .generate_plan import build_permission_items as build_permission_items
from .generate_plan import serialize_permission_items as serialize_permission_items
