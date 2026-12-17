#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件自有模型（骨架为空：需要数据面时在此声明）。

生成示例模型与 CRUD：``python manage.py xadmin package create <插件名> --with-demo-model``。
手写模型时的约定：

- 继承内核抽象基类（``common.plugin_sdk.DbAuditModel`` 等）：审计字段与软删除能力同源；
- 迁移放本包 ``migrations/``，由插件自行演进（宿主只执行 ``python manage.py migrate <包名>``）；
- 建表后跑 ``python manage.py makemigrations <包名>``，并补 ``seeds/menu.json`` 的权限点
  （未入库的权限点 = 非超管恒 403）。
"""
