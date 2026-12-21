#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""LDAP 绑定判定（identity 核心不直接依赖可选包模型）。"""

from typing import Any

from common.core.package.availability import is_package_enabled


def user_has_ldap_binding(user: Any) -> bool:
    """用户是否存在 LDAP 绑定；ldap 包未安装或被摘除时返回 False。"""
    if user is None or not is_package_enabled("ldap"):
        return False
    from django.apps import apps

    try:
        model = apps.get_model("ldap", "LdapUserBinding")
    except LookupError:
        return False
    return bool(model.objects.filter(user=user).exists())
