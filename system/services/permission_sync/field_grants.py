#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""字段白名单补齐与授权：同步前快照、按缺口补齐、批量填充、角色授予。

字段权限是 fail-closed 的零字段口径：白名单没覆盖绑定模型的组合，列表/详情输出空对象。
因此新增字段、新权限点、视图数据源模型迁移之后都要按缺口补齐——补齐**只增不减**，
不删除管理员已收敛的字段，可反复执行。
"""

from typing import Any

from django.db import transaction

from common.utils import get_logger
from identity.contracts import UserRole
from system.models import Menu, ModelLabelField

from .binding import _role_bindings_by_menu, model_field_nodes

logger = get_logger(__name__)


def snapshot_role_field_names() -> dict[str, set[str]]:
    """当前 ROLE 字段树快照：``{模型标签: {字段名}}``。

    在 ``sync_model_field()`` **之前**调用，用于识别「本次同步新引入的字段」。
    只统计 ROLE 根节点及其直接子节点（与运行时白名单取值面一致）。
    """

    roots = list(
        ModelLabelField.objects.filter(field_type=ModelLabelField.FieldChoices.ROLE, parent__isnull=True).values(
            "pk", "name"
        )
    )
    children: dict[Any, set[str]] = {}
    if roots:
        rows = ModelLabelField.objects.filter(
            parent__in=[root["pk"] for root in roots],
            field_type=ModelLabelField.FieldChoices.ROLE,
        ).values_list("parent_id", "name")
        for parent_id, name in rows:
            children.setdefault(parent_id, set()).add(name)
    return {root["name"]: children.get(root["pk"], set()) for root in roots}


def complete_field_permissions(
    roles: Any = None,
    *,
    dry_run: bool = False,
    only_new: bool = False,
    baseline: dict[str, set[str]] | None = None,
) -> Any:
    """把缺失字段补进已有角色白名单（**只增不减**）。

    新增字段后，旧角色的白名单不会自动包含它；字段权限是 fail-closed 的，表现就是
    新字段在列表/详情/元数据表单里静默消失。本函数按「权限点绑定模型 × 角色」补缺，
    不删除管理员已收敛的字段，可反复执行。

    两种模式：

    - ``only_new=True``（新增字段场景）：只补「本次同步新引入」的字段，需同时传入
      ``baseline``（同步前由 :func:`snapshot_role_field_names` 获取）。角色对某模型
      原本一个字段都没有时不会自动扩权（避免把敏感字段授予未配置该模型的角色）。
    - ``only_new=False``（升级补齐场景，供 ``post_upgrade`` 使用）：补齐绑定模型下
      所有缺失字段，语义与历史升级行为一致。

    ``dry_run`` 只返回待补列表、不写库。返回
    ``[(role, menu, [待补字段节点]), ...]``。
    """
    from system.models import FieldPermission

    if only_new and baseline is None:
        raise ValueError("only_new=True requires a baseline snapshot")

    role_queryset = UserRole.objects.filter(is_active=True).prefetch_related("menu")
    if roles is not None:
        role_queryset = role_queryset.filter(pk__in=[role.pk for role in roles])
    menus = list(
        Menu.objects.filter(menu_type=Menu.MenuChoices.PERMISSION, is_active=True)
        .filter(model__isnull=False)
        .distinct()
    )
    bindings = _role_bindings_by_menu(menus)
    root_pks = {node.pk for nodes in bindings.values() for node in nodes}
    if not root_pks:
        return []
    nodes_by_root: dict[Any, list[Any]] = {}
    for node in ModelLabelField.objects.filter(
        parent__in=root_pks, field_type=ModelLabelField.FieldChoices.ROLE
    ).order_by("name"):
        nodes_by_root.setdefault(node.parent_id, []).append(node)

    # 现有白名单一次读回：逐 (角色, 菜单) 回表在数百个角色×权限点组合下会放大成
    # 数千条查询，post_upgrade 每次升级都会走这里
    role_ids = list(role_queryset.values_list("pk", flat=True))
    permissions_by_pair: dict[tuple[Any, Any], Any] = {}
    existing_by_pair: dict[tuple[Any, Any], set[Any]] = {}
    if role_ids:
        for permission in FieldPermission.objects.filter(role_id__in=role_ids).prefetch_related("field"):
            pair = (permission.role_id, permission.menu_id)
            permissions_by_pair[pair] = permission
            existing_by_pair[pair] = {field.pk for field in permission.field.all()}

    completed: list[Any] = []
    for role in role_queryset:
        for menu in role.menu.all():
            roots = bindings.get(menu.pk) or []
            if not roots:
                continue
            pair = (role.pk, menu.pk)
            permission = permissions_by_pair.get(pair)
            existing = existing_by_pair.get(pair, set())
            missing: list[Any] = []
            for root in roots:
                fields = nodes_by_root.get(root.pk, [])
                if only_new:
                    # 角色对该模型原本无任何字段：不自动扩权，交由权限点/白名单初始化处理
                    if not any(field.pk in existing for field in fields):
                        continue
                    known = baseline.get(root.name, set()) if baseline else set()
                    missing.extend(field for field in fields if field.name not in known and field.pk not in existing)
                else:
                    missing.extend(field for field in fields if field.pk not in existing)
            if not missing:
                continue
            completed.append((role, menu, missing))
            if dry_run:
                continue
            if permission is None:
                permission = FieldPermission.objects.create(role=role, menu=menu)
            permission.field.add(*missing)
    if completed and not dry_run:
        logger.info("completed field permissions: %d (role, menu) pairs", len(completed))
    return completed


def fill_field_permissions(roles: Any = None) -> Any:
    """为「已获模型权限点、但白名单未覆盖该模型」的组合补齐该模型的全字段白名单。

    字段权限为 fail-closed 的零字段口径（见 ``common/core/serializers.py`` 的
    get_allow_fields）：角色在某权限点上没有覆盖绑定模型的白名单（无行 / 行为空 /
    白名单与绑定模型完全脱节）时，列表/详情输出空对象。演示账号与内置角色的白名单
    依赖种子静态列举，页面/权限点新增、视图模型迁移后容易漏配，本函数按缺口审计
    结果补齐——只补缺口；白名单已覆盖绑定模型字段的组合（含部分裁剪、或同时残留
    旧模型字段的情况）不覆盖，保证管理员在角色页的字段裁剪配置不被改写。

    ``roles`` 限定角色范围（默认全部启用角色）。返回补齐的 ``[(role, menu), ...]``。
    """
    from system.models import FieldPermission

    from .audit import audit_field_permissions

    items = audit_field_permissions(roles=roles)
    if not items:
        return []
    fields_by_menu = model_field_nodes([menu for _role, menu in items])
    # 按「字段集」分组：同一模型的权限点共享同一份白名单。
    # 曾经的形态是逐组合 ``get_or_create`` + ``.set()``——前者每个组合一次 SELECT、
    # 后者每次 DELETE+INSERT+SELECT 三条往返，角色×菜单数百时即数千条小查询，
    # 与读取侧 N+1 叠加后把种子收尾拖到分钟级（全量 pytest 尾部假死的直接燃料）。
    # 现在：一次查出全部已存在的组合（1 条 SQL），只对缺口逐个 create
    # （FieldPermission 的 id 由 save 路径拼装，bulk_create 拿不到，不能走批量插入）；
    # m2m 按组「一条 DELETE + 一条多值 INSERT」替代逐组合三连。
    groups: dict[tuple[int, ...], list[tuple[Any, Any, list[Any]]]] = {}
    for role, menu in items:
        fields = fields_by_menu.get(menu.pk) or []
        if not fields:
            continue
        key = tuple(sorted(field.pk for field in fields))
        groups.setdefault(key, []).append((role, menu, fields))
    if not groups:
        return []
    pairs = [(role, menu) for group in groups.values() for role, menu, _fields in group]
    existing = {
        (fp.role_id, fp.menu_id): fp
        for fp in FieldPermission.objects.filter(
            role__in={role for role, _menu in pairs}, menu__in={menu for _role, menu in pairs}
        )
    }
    filled = []
    through = FieldPermission.field.through
    with transaction.atomic():
        # 全部缺口一次性重写白名单（与逐组 .set() 同语义：先清后插）。分组只用于
        # 复用字段清单，DELETE 与 INSERT 都按「全部目标组合」合并成各一条多值语句——
        # 逐组发语句时，角色×菜单上百个缺口就是几百条 DELETE/INSERT 小往返。
        pks: list[Any] = []
        relations: list[tuple[Any, Any]] = []
        for group in groups.values():
            fields = group[0][2]
            for role, menu, _fields in group:
                fp = existing.get((role.pk, menu.pk))
                if fp is None:
                    fp = FieldPermission.objects.create(role=role, menu=menu)
                    existing[(role.pk, menu.pk)] = fp
                pks.append(fp.pk)
                relations.extend((fp.pk, field.pk) for field in fields)
                filled.append((role, menu))
        if pks:
            through.objects.filter(fieldpermission_id__in=pks).delete()
            through.objects.bulk_create(
                [through(fieldpermission_id=pk, modellabelfield_id=field_pk) for pk, field_pk in relations],
                ignore_conflicts=True,
                batch_size=1000,
            )
    if filled:
        logger.info(f"filled field permissions: {len(filled)} (role, menu) pairs")
    return filled


def grant_to_roles(created_menus: Any, perms: Any, parent_of_created: Any) -> Any:
    """把新建权限点授予「已拥有同模块权限点且拥有父菜单」的角色（可选，默认不执行）。"""
    granted = []
    for menu in created_menus:
        parent_id = parent_of_created.get(menu.pk)
        if not parent_id:
            # 无父菜单时 `sibling_ids` 会退化为全部顶层权限点，从而把新权限点授予
            # 「持有任一顶层权限点」的所有角色（静默扩大授权）；直接跳过不授予
            continue
        sibling_ids = [perm.pk for perm in perms if perm.parent_id == parent_id]
        if not sibling_ids:
            continue
        roles = UserRole.objects.filter(is_active=True, menu__pk__in=sibling_ids).filter(menu__pk=parent_id)
        for role in roles.distinct():
            role.menu.add(menu)
            granted.append((role.name, menu.name))
    return granted
