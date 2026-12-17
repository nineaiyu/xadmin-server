#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""devtools app 的权限同步声明：运行时插件与扩展管理端点的审计豁免。"""

from common.core.declarations import AppDeclarations

DECLARATIONS = AppDeclarations(
    app="devtools",
    # api/xadmin/plugins/* 与 api/xadmin/extensions-admin/*：不在 PERMISSION_SHOW_PREFIX
    # （框架未纳入菜单生成面），权限点手工维护在 system/seeds/menu.json 的
    # SystemCodeGen 页面下（口径同 message 的 api/chat/）
    audit_skip_prefixes=("api/xadmin/plugins", "api/xadmin/extensions-admin"),
)
