#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""open_platform app 的权限同步声明：已授权应用设置页的父菜单归属。"""

from common.core.declarations import AppDeclarations

DECLARATIONS = AppDeclarations(
    app="open_platform",
    parent_menu_map={
        # 开放平台设置页（第三方登录授权应用）：typed 配置端点无同源权限点，按前缀归属。
        # 值是 (权限码后缀, 父菜单 name)：同一页面下多个视图集需要各自的权限码后缀。
        "api/identity/authorized-applications": ("AuthorizedApplication", "SettingOpenPlatform"),
    },
)
