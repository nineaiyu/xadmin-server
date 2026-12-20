#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""菜单 / 字段级权限解析：角色 ∪ 部门授权谓词、用户权限束与字段白名单。

自 ``common.core.permission`` 按职责拆出（该模块保留同名再导出，导入路径与对象身份
不变），本模块只放「谁被授权了哪些菜单 / 字段」的纯解析函数：

- ``role_dept_q``：菜单与字段权限两张表共用的授权谓词（关系名参数化）；
- ``get_user_menu_queryset``：用户可见菜单查询集（含功能模块裁剪）；
- ``user_permission_bundle``：用户权限束——该用户的全部权限点 + 字段白名单，一组查询
  取齐，按权限版本签名缓存（``common.core.permission_version``）：授权变更即翻版本，
  旧条目立即不可达，不靠按键删除，也不靠短 TTL 收敛；
- ``get_user_field_queryset`` / ``get_user_field_queryset_for_menus``：权限束上的字段
  白名单视图。
"""

from collections import defaultdict
from typing import Any

from django.db.models import Q

from common.contracts import FieldPermission, Menu
from common.core import permission_version
from common.core.modules import filter_menu_queryset
from common.core.request_memo import request_memo
from common.decorators import MagicCacheData

# 显式公开面：内核严格类型口径（no_implicit_reexport）下再导出必须经 __all__ 声明
__all__ = (
    "PERMISSION_BUNDLE_TIMEOUT",
    "bundle_cache_key",
    "build_user_permission_bundle",
    "get_user_field_queryset",
    "get_user_field_queryset_for_menus",
    "get_user_menu_queryset",
    "get_user_readonly_field_queryset",
    "get_user_readonly_fields_for_menus",
    "get_user_menu_queryset_from",
    "role_dept_q",
    "user_permission_bundle",
    "user_visible_model_fields",
)

#: 权限束缓存时长：与历史接口权限映射同口径（24h），正确性由权限版本翻转保证，TTL 仅兜底
PERMISSION_BUNDLE_TIMEOUT = 3600 * 24


def bundle_cache_key(user_pk: Any, signature: str) -> str:
    """权限束的完整缓存键（与 ``MagicCacheData`` 的拼接口径一致，供版本翻转时清理旧条目）。"""
    return f"magic_cache_data_get_user_permission_bundle_{user_pk}_{signature}"


permission_version.register_user_scoped_key(bundle_cache_key)


def _role_dept_q(roles: list[Any], dept: Any, role_field: str) -> tuple[Q, bool]:
    """``role_dept_q`` 的纯计算部分：入参取已加载的角色列表与部门，避免重复查询。"""
    q = Q()
    has_role = False
    if roles:
        q |= Q(**{f"{role_field}__in": roles}) & Q(**{f"{role_field}__is_active": True})
        has_role = True
    if dept:
        q |= Q(**{f"{role_field}__deptinfo": dept}) & Q(**{f"{role_field}__deptinfo__is_active": True})
        has_role = True
    return q, has_role


def role_dept_q(user_obj: Any, role_field: str) -> tuple[Q, bool]:
    """「角色 ∪ 部门」授权 Q（菜单与字段权限两张表的关系名不同，按 ``role_field`` 参数化）。

    角色列表只取一次复用（原逐个 exists()/count() + all() 会对同一关系重复查询）。
    返回 (Q, 是否有授权来源)。

    业务侧的字段白名单解析（如数据集 ``viewer_visible_fields``）必须复用本函数，
    不要镜像同一安全谓词——两处漂移会让「谁能看到哪些字段」出现静默差异。
    """
    return _role_dept_q(list(user_obj.roles.all()), user_obj.dept, role_field)


def _bound_models(menu_pks: set[str]) -> dict[str, str]:
    """权限点 → 绑定模型主键（一个权限点绑定多个模型时取主键最小者，结果确定；未绑定为缺席）。"""
    bound: dict[str, str] = {}
    through_rows = Menu.model.through.objects.filter(menu_id__in=menu_pks).values_list("menu_id", "modellabelfield_id")
    for menu_id, model_id in through_rows.order_by("modellabelfield_id"):
        bound.setdefault(str(menu_id), str(model_id))
    return bound


def build_user_permission_bundle(user_obj: Any) -> dict[str, Any]:
    """现算用户权限束。

    结构（只读，调用方不得修改）::

        {
          "menus":  {请求方法: {path: [(菜单主键, 权限码, 绑定模型)]}},
          "fields": {权限点主键: {模型标签: {字段名}}},
          "readonly_fields": {权限点主键: {模型标签: {字段名}}},
          "index":  {权限点主键: 权限码},
        }

    - ``menus`` 与历史 ``get_user_permission_menus`` 的单方法输出同形，这里一次取齐全部方法；
    - ``fields`` 是该用户（直挂角色 ∪ 部门挂角色）的全部字段白名单，按权限点主键分组；
    - ``readonly_fields`` 是同口径的只读字段集合（与 ``fields`` 取交集后仅保留可见字段）；
    - ``index`` 供数据范围解析按权限点主键直接拿到权限码，不必回表查菜单名。
    """
    roles = list(user_obj.roles.all())
    dept = getattr(user_obj, "dept", None)
    menus: dict[str, dict[str, list[tuple[Any, str, Any]]]] = {}
    index: dict[str, str] = {}
    menu_queryset = get_user_menu_queryset_from(roles, dept)
    if menu_queryset is not None:
        # {方法: {path: {(菜单主键, 权限码): None}}}：内层字典作有序集合，去重并保持查询返回顺序
        grouped: dict[str, dict[str, dict[tuple[Any, str], None]]] = defaultdict(lambda: defaultdict(dict))
        entries: dict[tuple[Any, str], None] = {}  # 全部 (菜单主键, 权限码)，作有序集合
        rows = (
            menu_queryset.filter(menu_type=Menu.MenuChoices.PERMISSION)
            .values_list("method", "path", "pk", "name")
            .distinct()
        )
        for method, path, menu_pk, name in rows:
            grouped[str(method)][path][(menu_pk, str(name))] = None
            entries[(menu_pk, str(name))] = None
            index[str(menu_pk)] = str(name)
        bound_models = _bound_models({str(menu_pk) for menu_pk, _name in entries})
        menus = {
            method: {
                path: [(menu_pk, name, bound_models.get(str(menu_pk))) for menu_pk, name in by_path]
                for path, by_path in grouped_paths.items()
            }
            for method, grouped_paths in grouped.items()
        }
    q, has_q = _role_dept_q(roles, dept, "role")
    field_rows: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    readonly_rows: dict[str, dict[str, set[str]]] = {}
    if has_q:
        # 用户查询用户权限，无需使用权限过滤
        # 空白名单的授权行（字段被全部移除）不产出条目：不排除会得到 {None: {None}}
        for menu_id, parent_name, field_name in (
            FieldPermission.objects.filter(q, field__isnull=False)
            .values_list("menu_id", "field__parent__name", "field__name")
            .distinct()
        ):
            field_rows[str(menu_id)][parent_name].add(field_name)
        # 只读字段只在可见白名单内生效（readonly ∩ field），白名单外的只读记录不产出噪声
        for menu_id, parent_name, field_name in (
            FieldPermission.objects.filter(q, field__isnull=False, readonly_field__isnull=False)
            .values_list("menu_id", "readonly_field__parent__name", "readonly_field__name")
            .distinct()
        ):
            menu_key = str(menu_id)
            if field_name in field_rows.get(menu_key, {}).get(parent_name, ()):
                readonly_rows.setdefault(menu_key, {}).setdefault(parent_name, set()).add(field_name)
    return {
        "menus": menus,
        "fields": {menu_id: dict(models) for menu_id, models in field_rows.items()},
        "readonly_fields": {
            menu_id: {parent_name: set(field_names) for parent_name, field_names in models.items()}
            for menu_id, models in readonly_rows.items()
        },
        "index": index,
    }


def _bundle_key_suffix(user_obj: Any) -> str:
    return f"{user_obj.pk}_{permission_version.signature(user_obj.pk)}"


@MagicCacheData.make_cache(timeout=PERMISSION_BUNDLE_TIMEOUT, key_func=_bundle_key_suffix)
def get_user_permission_bundle(user_obj: Any) -> Any:
    """用户权限束（按权限版本签名缓存）；只读。"""
    return build_user_permission_bundle(user_obj)


def user_permission_bundle(user_obj: Any) -> dict[str, Any]:
    """用户权限束入口：请求级 memo + 版本签名缓存；版本不可读（缓存故障）时直算、不缓存。"""
    sig = permission_version.signature(user_obj.pk)
    if sig is None:
        return build_user_permission_bundle(user_obj)
    bundle: dict[str, Any] = request_memo(
        ("permission_bundle", user_obj.pk, sig), lambda: get_user_permission_bundle(user_obj)
    )
    return bundle


def get_user_menu_queryset_from(roles: list[Any], dept: Any) -> Any:
    """按已加载的角色列表与部门取可见菜单查询集（无授权来源返回 None）。"""
    q, has_role = _role_dept_q(roles, dept, "userrole")
    if has_role:
        # 菜单通过角色控制，就不用再次通过数据权限过滤了，要不然还得两个地方都得配置
        # 功能模块裁剪：停用模块的菜单子树与权限码在此统一隐藏（未配置停用模块时零开销）
        return filter_menu_queryset(Menu.objects.filter(is_active=True).filter(q))
    return None


def get_user_menu_queryset(user_obj: Any) -> Any:
    """用户可见菜单查询集（直挂角色 ∪ 部门挂角色，含功能模块裁剪）；无授权来源返回 None。"""
    return get_user_menu_queryset_from(list(user_obj.roles.all()), user_obj.dept)


def _menu_key(menu: Any) -> str:
    """权限点键归一：模型实例取主键（``str(menu)`` 是名称，不是主键），主键值原样转串。"""
    return str(getattr(menu, "pk", menu))


def get_user_field_queryset(user_obj: Any, menu: Any) -> Any:
    """单个权限点的字段白名单：``{模型标签: {字段名}}``（取自权限束，未配置即空）。"""
    return {
        parent_name: set(field_names)
        for parent_name, field_names in user_permission_bundle(user_obj)["fields"].get(_menu_key(menu), {}).items()
    }


def get_user_field_queryset_for_menus(user_obj: Any, menus: Any) -> Any:
    """同端点多个权限点的字段权限并集（用户同时持有多个码时取并集）。"""
    merged: dict[str, set[str]] = defaultdict(set)
    bundle_fields = user_permission_bundle(user_obj)["fields"]
    for menu in menus:
        for parent_name, field_names in bundle_fields.get(_menu_key(menu), {}).items():
            merged[parent_name].update(field_names)
    return dict(merged)


def get_user_readonly_field_queryset(user_obj: Any, menu: Any) -> dict[str, set[str]]:
    """单个权限点的只读字段集合：``{模型标签: {字段名}}``（已与可见白名单取交集）。"""
    return {
        parent_name: set(field_names)
        for parent_name, field_names in user_permission_bundle(user_obj)["readonly_fields"]
        .get(_menu_key(menu), {})
        .items()
    }


def get_user_readonly_fields_for_menus(user_obj: Any, menus: Any) -> dict[str, set[str]]:
    """同端点多个权限点的只读字段并集（按模型标签聚合，与可见白名单同源取并集）。"""
    merged: dict[str, set[str]] = defaultdict(set)
    bundle_readonly = user_permission_bundle(user_obj)["readonly_fields"]
    for menu in menus:
        for parent_name, field_names in bundle_readonly.get(_menu_key(menu), {}).items():
            merged[parent_name].update(field_names)
    return dict(merged)


def user_visible_model_fields(user_obj: Any, model_label: Any) -> set[str] | None:
    """用户对某模型的可见字段并集（跨其全部权限点）；超管返回 ``None``（不裁剪）。

    供「没有权限点上下文」的消费面判定字段可见性——例如对所有登录用户放行的
    ``search-fields`` 元数据接口：白名单出口不装载 ``request.fields``，但筛选项元数据
    描述的是另一个接口的字段面，仍必须按该用户的字段授权裁剪，不能成为隐藏字段的
    枚举出口。有权限点上下文的请求应优先用 ``request.fields``（精确到接口）。
    """
    if getattr(user_obj, "is_superuser", False):
        return None
    visible: set[str] = set()
    for models in user_permission_bundle(user_obj)["fields"].values():
        visible.update(models.get(str(model_label), ()))
    return visible
