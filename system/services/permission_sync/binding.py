#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""权限点模型绑定：规划校正与落库。

CRUD 动作需绑定视图数据源模型（角色页字段权限的前提），导入导出链保持空绑定
（字段权限按运行时规则回退到 list/create 菜单）。陈旧绑定是视图数据源模型迁移后的
失效残留：它在字段权限补齐时会被当作有效绑定，把「白名单与当前模型脱节」掩盖成
"已配置"，因此与补绑定一并校正。
"""

from typing import Any

from django.db import transaction
from django.db.models import Prefetch

from common.utils import get_logger
from system.models import Menu, ModelLabelField
from system.utils.platform.menu import get_related_models

from .constants import CRUD_BIND_ACTIONS, IMPORT_EXPORT_ACTIONS
from .declarations import RUNTIME_PERMISSION_PREFIXES
from .types import BindingFix

logger = get_logger(__name__)


def related_model_labels(view_cls: Any) -> Any:
    try:
        model = view_cls.queryset.model
    except Exception as e:  # noqa: BLE001 无 queryset 的视图（APIView/自定义）不参与绑定
        logger.debug(f"view has no queryset, skip model binding: {view_cls} {e}")
        return set()
    try:
        return set(get_related_models(model))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"get related models failed: {view_cls} {e}")
        return set()


def _role_root_pks(labels: Any) -> Any:
    return set(
        ModelLabelField.objects.filter(
            field_type=ModelLabelField.FieldChoices.ROLE, parent=None, name__in=list(labels)
        ).values_list("pk", flat=True)
    )


def plan_binding_fixes(routes: Any, perms: Any) -> Any:
    """规划模型绑定校正：CRUD 补绑定 + 陈旧绑定收缩；导入导出链清空绑定。

    陈旧绑定（``current - expected``）是视图数据源模型迁移后的失效残留：它在字段权限
    补齐时会被当作有效绑定，把「白名单与当前模型脱节」掩盖成"已配置"（见
    ``audit_field_permissions`` 的判定口径），因此与补绑定一并校正。
    """
    route_by_path = {}
    for route in routes:
        route_by_path[route.url] = route
        route_by_path[route.url.rstrip("$")] = route
    perms = list(perms)
    fixes = []
    # 同一视图的模型绑定只查一次：逐个权限点回表会把数百个权限点放大成数百条查询
    root_cache: dict[frozenset[str], set[Any]] = {}
    # 现存绑定同样一次读回：``perm.model.values_list()`` 是 m2m，逐权限点读会把
    # 全量同步（种子收尾 / post_upgrade 每次升级）放大成数百条小往返
    current_by_menu: dict[Any, set[Any]] = {}
    menu_ids = [perm.pk for perm in perms]
    if menu_ids:
        through = Menu.model.through
        for menu_id, field_id in through.objects.filter(menu_id__in=menu_ids).values_list(
            "menu_id", "modellabelfield_id"
        ):
            current_by_menu.setdefault(menu_id, set()).add(field_id)
    for perm in perms:
        if str(perm.pk).startswith(RUNTIME_PERMISSION_PREFIXES):
            # 运行时模块权限点（演示示例等）：绑定由模块自身的种子命令维护
            # （如示例图书的「变更历史」刻意不绑模型，复用系统端点会让扫描误判为 CRUD 动作）
            continue
        # 权限点路径两种写法并存（种子多带 `$`，生成器产物也带），两种都试
        route = route_by_path.get(perm.path) or route_by_path.get(f"{perm.path}$")
        if not route:
            continue
        action = (route.actions or {}).get((perm.method or "").lower())
        if not action:
            continue
        current = current_by_menu.get(perm.pk, set())
        if action in CRUD_BIND_ACTIONS:
            labels = frozenset(related_model_labels(route.view_cls))
            if labels not in root_cache:
                root_cache[labels] = _role_root_pks(labels)
            expected = root_cache[labels]
            if not expected:
                # 视图无模型（APIView / 自定义端点）：无法判定陈旧，不触动手工绑定
                continue
            missing = expected - current
            stale = current - expected
            if missing or stale:
                mode = "shrink" if stale and not missing else ("add" if missing and not stale else "adjust")
                fixes.append(
                    BindingFix(
                        menu=perm,
                        action=action,
                        mode=mode,
                        current=current,
                        # 保留仍相关的既有绑定 + 补齐缺失；等价于 expected
                        expected=(current | expected) - stale,
                    )
                )
        elif action in IMPORT_EXPORT_ACTIONS and current:
            fixes.append(BindingFix(menu=perm, action=action, mode="clear", current=current, expected=set()))
    return fixes


def apply_binding_fixes(fixes: Any) -> Any:
    with transaction.atomic():
        for fix in fixes:
            fix.menu.model.set(fix.expected)
    return len(fixes)


def _role_bindings_by_menu(menus: Any) -> dict[Any, list[Any]]:
    """批量取「菜单 → 已绑定的角色字段树根节点」，替代逐菜单的 ``menu.model`` 读取。

    ``menu.model`` 是 m2m：逐菜单读取时「取值为 ROLE 的根节点」与「取全部绑定节点」
    各发一条查询，菜单数百时即数百条 N+1 小往返（种子收尾的全量审计每轮都跑这份
    读取）。一次预取把它收敛成 2 条查询，判定口径不变（仍只取 ``field_type=ROLE``）。
    """
    if not menus:
        return {}
    role_bindings = Prefetch(
        "model",
        queryset=ModelLabelField.objects.filter(field_type=ModelLabelField.FieldChoices.ROLE),
        to_attr="role_bindings",
    )
    fetched = {
        menu.pk: menu
        for menu in Menu.objects.filter(pk__in=[menu.pk for menu in menus]).prefetch_related(role_bindings)
    }
    return {menu.pk: getattr(fetched.get(menu.pk), "role_bindings", []) for menu in menus}


def model_field_nodes(menus: Any) -> Any:
    """按权限点取「绑定模型（角色字段树根节点）下全部字段节点」，无绑定的返回空表。

    字段白名单的取值面就是权限点 ``Menu.model`` 指向的模型：字段权限是角色×权限点
    ×字段三元组，字段节点取自角色字段树（``field_type=ROLE``），与运行时装载
    （``get_user_field_queryset`` 按 ``field__parent__name + field__name`` 取值）同源。
    """
    menus = list(menus)
    bindings = _role_bindings_by_menu(menus)
    root_pks = {node.pk for nodes in bindings.values() for node in nodes}
    grouped: dict[Any, list[Any]] = {}
    if not root_pks:
        return {}
    for node in ModelLabelField.objects.filter(
        parent__in=root_pks, field_type=ModelLabelField.FieldChoices.ROLE
    ).order_by("name"):
        grouped.setdefault(node.parent_id, []).append(node)
    result = {}
    for menu in menus:
        fields = []
        for root in bindings.get(menu.pk, []):
            fields.extend(grouped.get(root.pk, []))
        result[menu.pk] = fields
    return result
