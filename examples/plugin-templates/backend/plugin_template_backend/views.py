#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件视图（骨架为空：在此声明 ViewSet）。

约定：列表能力走 ``common.plugin_sdk.BaseModelSet``（CRUD + 元数据端点一次到手）；
视图类与 ``@action`` 方法的 docstring 首行是菜单显示名（≤24 字、不带句号）；
新增 action 必须同步 ``seeds/menu.json`` 权限点，否则非超管恒 403。
生成示例 ViewSet：``python manage.py xadmin package create <插件名> --with-demo-model``。
"""
