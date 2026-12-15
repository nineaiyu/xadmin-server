#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""字段级权限解析：角色 ∪ 部门授权谓词、可见菜单与字段白名单。

自 ``common.core.permission`` 按职责拆出（该模块保留同名再导出，导入路径与对象身份
不变），本模块只放「谁被授权了哪些菜单 / 字段」的纯解析函数：

- ``role_dept_q``：菜单与字段权限两张表共用的授权谓词（关系名参数化）；
- ``get_user_menu_queryset``：用户可见菜单查询集（含功能模块裁剪）；
- ``get_user_field_queryset``：单个权限点的字段白名单（10s 缓存）；
- ``get_user_field_queryset_for_menus``：同端点多个权限点的字段白名单并集。
"""

from collections import defaultdict
from typing import Any

from django.db.models import Q

from common.contracts import FieldPermission, Menu
from common.core.modules import filter_menu_queryset
from common.decorators import MagicCacheData


def role_dept_q(user_obj: Any, role_field: str) -> tuple[Q, bool]:
    """「角色 ∪ 部门」授权 Q（菜单与字段权限两张表的关系名不同，按 ``role_field`` 参数化）。

    角色列表只取一次复用（原逐个 exists()/count() + all() 会对同一关系重复查询）。
    返回 (Q, 是否有授权来源)。

    业务侧的字段白名单解析（如数据集 ``viewer_visible_fields``）必须复用本函数，
    不要镜像同一安全谓词——两处漂移会让「谁能看到哪些字段」出现静默差异。
    """
    q = Q()
    has_role = False
    roles = list(user_obj.roles.all())
    if roles:
        q |= Q(**{f"{role_field}__in": roles}) & Q(**{f"{role_field}__is_active": True})
        has_role = True
    if user_obj.dept:
        q |= Q(**{f"{role_field}__deptinfo": user_obj.dept}) & Q(**{f"{role_field}__deptinfo__is_active": True})
        has_role = True
    return q, has_role


def get_user_menu_queryset(user_obj: Any) -> Any:
    q, has_role = role_dept_q(user_obj, "userrole")
    if has_role:
        # return get_filter_queryset(Menu.objects.filter(is_active=True).filter(q), user_obj)
        # 菜单通过角色控制，就不用再次通过数据权限过滤了，要不然还得两个地方都得配置
        # 功能模块裁剪：停用模块的菜单子树与权限码在此统一隐藏（未配置停用模块时零开销）
        return filter_menu_queryset(Menu.objects.filter(is_active=True).filter(q))
    return None


@MagicCacheData.make_cache(timeout=10, key_func=lambda *args: f"{args[0].pk}_{args[1]}")
def get_user_field_queryset(user_obj: Any, menu: Any) -> Any:
    q, has_q = role_dept_q(user_obj, "role")
    data: dict[str, set[str]] = defaultdict(set)
    if has_q:
        # queryset = get_filter_queryset(FieldPermission.objects.filter(q), user_obj).filter(menu=menu)
        queryset = FieldPermission.objects.filter(q).filter(menu=menu)  # 用户查询用户权限，无需使用权限过滤
        for parent_name, field_name in queryset.values_list("field__parent__name", "field__name").distinct():
            data[parent_name].add(field_name)
    return dict(data)


def get_user_field_queryset_for_menus(user_obj: Any, menus: Any) -> Any:
    """同端点多个权限点的字段权限并集（用户同时持有多个码时取并集）。"""
    merged: dict[str, set[str]] = defaultdict(set)
    for menu in menus:
        for parent_name, field_names in get_user_field_queryset(user_obj, menu).items():
            merged[parent_name].update(field_names)
    return dict(merged)
