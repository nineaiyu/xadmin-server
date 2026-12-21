#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""LDAP 设置路由注册：视图实现位于本包，路由挂载在 settings 的 ``/api/settings/`` 下。

调用方（``settings/urls.py``）只传自己的 router，path / basename 保持与原注册一致。
"""

from typing import Any

from ldap.views import LdapServerSettingViewSet


def register_settings(router: Any) -> None:
    """在 settings router 上注册 LDAP 设置视图。"""
    router.register("ldap", LdapServerSettingViewSet, basename="ldap-server")
