#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件序列化器（骨架为空：与视图一并声明）。

约定：业务模型用 ``common.plugin_sdk.BaseModelSerializer``；``Meta.table_fields``
决定前端列表列与搜索区字段（前端 RePlusPage 直接消费，页面不写列定义）。
生成示例序列化器：``python manage.py xadmin package create <插件名> --with-demo-model``。
"""
