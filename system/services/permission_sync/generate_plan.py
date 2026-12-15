#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单页「自动添加API权限」的权限点构造与预览载荷（只读，不落库）。

构造与预览共用 :func:`build_permission_items`，保证「所见即所得」：预览显示 create
的条目，落库阶段才可能被唯一约束跳过，因此既有菜单按**跨类型**查（唯一约束是
「未删除同名」而非「同名权限点」）。
"""

from typing import Any

from system.models import Menu, ModelLabelField

from .types import PERMISSION_MENU_RANK_BASE


def build_permission_items(
    instance: Any, permissions: Any, skip_existing: Any
) -> list[tuple[str, Any, dict[str, Any]]]:
    """构造待写入的权限点（只读，不落库）。

    返回 ``(action, 已有菜单或 None, 数据)`` 列表：``action=create`` 为新建（标题前缀 C-），
    ``update`` 为覆盖既有权限点（前缀 U-），``conflict`` 为权限码被页面/目录菜单同名占用
    （数据里带 ``reason``，落库阶段直接报错而不是让唯一约束静默跳过）；``skip_existing``
    命中「同名未删除菜单」时整体跳过——预览与执行共用本方法，保证「所见即所得」。

    既有菜单按**跨类型**查（唯一约束是「未删除同名」而非「同名权限点」）：
    只按 ``menu_type=PERMISSION`` 查会让预览显示 create，落库却被 ``ignore_conflicts``
    跳过。既有菜单与角色模型清单各以一次 ``__in`` 批量查询取回，避免逐权限点回表；
    meta 一并 select_related，供覆盖更新时直接改标题。
    """
    permissions = list(permissions)
    if not permissions:
        return []
    existing = {
        menu.name: menu
        for menu in Menu.objects.filter(
            name__in=[permission.get("code") for permission in permissions],
        ).select_related("meta")
    }
    role_models: dict[str, list[Any]] = {}
    role_labels = {label for permission in permissions for label in permission.get("models")}
    if role_labels:
        fields = ModelLabelField.objects.filter(field_type=ModelLabelField.FieldChoices.ROLE, name__in=role_labels)
        for field in fields:
            role_models.setdefault(field.name, []).append(field)

    items = []
    rank = PERMISSION_MENU_RANK_BASE
    for permission in permissions:
        rank += 1
        models = [field for label in permission.get("models") for field in role_models.get(label, [])]
        data = {
            "rank": rank,
            "is_active": True,
            "menu_type": Menu.MenuChoices.PERMISSION,
            "name": permission.get("code"),
            "parent": instance,
            "path": permission.get("url"),
            "method": permission.get("method"),
            "model": models,
            "meta": {"title": permission.get("description")[:250]},
        }
        permission_menu = existing.get(data["name"])
        if permission_menu and skip_existing:
            continue
        if permission_menu is not None and permission_menu.menu_type != Menu.MenuChoices.PERMISSION:
            data["reason"] = (
                f"权限码 {data['name']} 已被{permission_menu.get_menu_type_display()}"
                f"「{permission_menu.meta.title}」占用（pk={permission_menu.pk}）"
            )
            items.append(("conflict", None, data))
            continue
        action = "update" if permission_menu else "create"
        data["meta"]["title"] = ("U-" if permission_menu else "C-") + data["meta"]["title"]
        items.append((action, permission_menu, data))
    return items


def serialize_permission_items(items: Any) -> dict[str, Any]:
    """预览载荷：逐条给出动作、权限码、接口与标题，附新建/覆盖/冲突计数。"""
    results = []
    for action, _target, data in items:
        item = {
            "action": action,
            "name": data["name"],
            "path": data["path"],
            "method": data["method"],
            "title": data["meta"]["title"],
        }
        if data.get("reason"):
            item["reason"] = data["reason"]
        results.append(item)
    return {
        "results": results,
        "create_count": len([item for item in results if item["action"] == "create"]),
        "update_count": len([item for item in results if item["action"] == "update"]),
        "conflict_count": len([item for item in results if item["action"] == "conflict"]),
    }
