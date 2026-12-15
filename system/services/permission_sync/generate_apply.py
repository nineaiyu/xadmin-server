#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单页「自动添加API权限」的权限点落库与模型关联同步。

构造与预览见 :mod:`generate_plan`；本模块只负责写入（覆盖更新、新建、中间表差集同步），
整批落库在一个事务里完成。
"""

from typing import Any

from django.db import transaction
from django.utils import timezone

from system.models import Menu, MenuMeta


def save_permission_items(items: Any, user: Any = None) -> list[Any]:
    """批量落库权限点并返回落库实例。

    信号抑制（menu 的 post_save 缓存清理）由**调用方装饰**（见菜单视图薄委托）：
    服务内核不静态依赖 system.signal_handler，避免「services 包 → 信号模块」
    的静态环（mypy 全仓分析下会把函数内 identity.services 取值降级为 Any）。

    覆盖更新与新创建各走一支批量写入，整个落库过程原子提交。若逐条保存触发信号，
    会按每个权限点各自扫一遍用户/角色/部门（同一批内重复扫描）；改为收集实例后
    一次精确失效，保证「被覆盖更新的子权限点」也进失效集——只失效父菜单会让
    这些用户最长 24h 持旧权限（路由缓存 TTL）。creator/modifier 原由全局 pre_save
    信号按请求用户补齐，批量写入不触发信号，按同一口径显式赋值。

    与页面/目录菜单同名的权限码**不落库而是报错**：唯一约束是「未删除同名」，
    继续写入只会被 ``ignore_conflicts`` 静默跳过（预览说 create、实际一行没建）。
    """
    conflicts = [data.get("reason") or data["name"] for action, _menu, data in items if action == "conflict"]
    if conflicts:
        from rest_framework.exceptions import ValidationError

        raise ValidationError(f"权限码与既有页面/目录菜单同名，未落库：{'；'.join(conflicts)}")
    # 同一批出现重复权限码时按顺序收敛：覆盖更新后写生效（与逐条保存一致），新建先到先得
    updates: dict[str, Any] = {}
    creates: dict[str, Any] = {}
    for _action, permission_menu, data in items:
        if permission_menu is not None:
            updates[permission_menu.pk] = (permission_menu, data)
        else:
            creates.setdefault(data["name"], data)
    with transaction.atomic():
        saved = _update_permission_items(list(updates.values()), user)
        saved += _create_permission_items(list(creates.values()), user)
    return saved


def _update_permission_items(updates: Any, user: Any) -> list[Any]:
    """覆盖既有权限点：菜单行与 meta 标题各一次批量 UPDATE，角色模型按差集同步。"""
    if not updates:
        return []
    updated_time = timezone.now()
    metas = []
    for permission_menu, data in updates:
        for field in ("rank", "is_active", "menu_type", "name", "parent", "path", "method"):
            setattr(permission_menu, field, data[field])
        permission_menu.modifier = user
        permission_menu.updated_time = updated_time
        meta = permission_menu.meta
        meta.title = data["meta"]["title"]
        meta.modifier = user
        meta.updated_time = updated_time
        metas.append(meta)
    menus = [menu for menu, _data in updates]
    Menu.objects.bulk_update(
        menus,
        fields=["rank", "is_active", "menu_type", "name", "parent", "path", "method", "modifier", "updated_time"],
    )
    MenuMeta.objects.bulk_update(metas, fields=["title", "modifier", "updated_time"])
    sync_permission_models([(menu, data["model"]) for menu, data in updates])
    return menus


def _create_permission_items(creates: Any, user: Any) -> list[Any]:
    """新建权限点：meta 先批量落库取得主键回填 meta_id，菜单行随后批量落库。

    活跃行名称唯一约束兜底并发冲突，冲突行被数据库跳过；按主键回读实际
    落库实例，角色模型关联只建给真实存在的菜单行。
    """
    if not creates:
        return []
    dept = getattr(user, "dept", None)
    models_by_name = {data["name"]: data["model"] for data in creates}
    metas = MenuMeta.objects.bulk_create(
        [MenuMeta(title=data["meta"]["title"], creator=user, modifier=user, dept_belong=dept) for data in creates]
    )
    menus = Menu.objects.bulk_create(
        [
            Menu(
                rank=data["rank"],
                is_active=data["is_active"],
                menu_type=data["menu_type"],
                name=data["name"],
                parent=data["parent"],
                path=data["path"],
                method=data["method"],
                meta=meta,
                creator=user,
                modifier=user,
                dept_belong=dept,
            )
            for data, meta in zip(creates, metas, strict=True)
        ],
        ignore_conflicts=True,
    )
    # ignore_conflicts 无法区分被跳过的冲突行，按主键回读实际落库实例
    saved = list(Menu.objects.filter(pk__in=[menu.pk for menu in menus]).select_related("meta"))
    saved_meta_ids = {menu.meta_id for menu in saved}
    orphan_metas = [meta.pk for meta in metas if meta.pk not in saved_meta_ids]
    if orphan_metas:
        # 同名活跃行冲突被跳过的菜单：meta 已插入但没有任何菜单引用，
        # 不清理会随每次同步累积成孤儿元数据
        MenuMeta.objects.filter(pk__in=orphan_metas).delete()
    if saved:
        Menu.model.through.objects.bulk_create(
            [
                Menu.model.through(menu=menu, modellabelfield=field)
                for menu in saved
                for field in models_by_name.get(menu.name, [])
            ]
        )
    return saved


def sync_permission_models(menu_model_pairs: Any) -> None:
    """把 ``[(menu, models)]`` 的角色模型关联同步进中间表（等价于逐实例 ``set()``）。

    现有关联一次读回后按差集增删，避免每权限点各查一遍。
    """
    if not menu_model_pairs:
        return
    through = Menu.model.through
    menu_ids = [menu.pk for menu, _models in menu_model_pairs]
    rows = list(through.objects.filter(menu_id__in=menu_ids).values_list("pk", "menu_id", "modellabelfield_id"))
    desired = {(menu.pk, field.pk) for menu, models in menu_model_pairs for field in models}
    current = {(menu_id, field_id) for _pk, menu_id, field_id in rows}
    stale_pks = [pk for pk, menu_id, field_id in rows if (menu_id, field_id) not in desired]
    fresh_pairs = desired - current
    if stale_pks:
        through.objects.filter(pk__in=stale_pks).delete()
    if fresh_pairs:
        through.objects.bulk_create(
            [through(menu_id=menu_id, modellabelfield_id=field_id) for menu_id, field_id in fresh_pairs]
        )
