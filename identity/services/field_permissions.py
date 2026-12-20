#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色字段授权写入：按目标形态差量同步，写完各失效一次。

角色页一次提交整份 ``{权限点: [字段]}``。历史上「全删重建」且逐行经序列化器保存：每行触发
两次模型信号（行保存 + 字段关系变更），每次信号都翻转角色成员的权限版本并失效元数据载荷
——一次勾选几十个权限点就是上百次失效放大。这里只写真正变化的部分：新增行与字段关系的
增删走批量写入（不经模型信号），结束后按角色各失效一次。被移除的权限点仍走标准删除，
保留删除信号语义。
"""

from typing import Any

from common.signal_handlers import on_create_set_creator, on_update_set_modifier
from common.utils import get_logger
from system.contracts import FieldPermission

__all__ = [
    "current_field_grants",
    "current_readonly_field_grants",
    "normalize_field_grants",
    "sync_role_field_permissions",
]

logger = get_logger(__name__)


def normalize_field_grants(fields: Any) -> dict[str, list[str]]:
    """提交形态归一化：``{权限点主键: 排序后的字段主键}``（与回显 / 导入导出同一口径）。"""
    return {str(menu): sorted(str(pk) for pk in field_pks or []) for menu, field_pks in (fields or {}).items()}


def current_field_grants(role: Any) -> dict[str, set[str]]:
    """角色现有的字段授权：``{权限点主键: {字段主键}}``（有行无字段的授权行映射为空集）。"""
    current: dict[str, set[str]] = {
        str(menu_id): set() for menu_id in FieldPermission.objects.filter(role=role).values_list("menu_id", flat=True)
    }
    rows = FieldPermission.field.through.objects.filter(fieldpermission__role=role).values_list(
        "fieldpermission__menu_id", "modellabelfield_id"
    )
    for menu_id, field_id in rows:
        current.setdefault(str(menu_id), set()).add(str(field_id))
    return current


def _row_pk(role: Any, menu_id: str) -> str:
    """授权行主键：``FieldPermission.save`` 的口径（``{角色主键}-{权限点主键}``）。"""
    return f"{role.pk}-{menu_id}"


def _invalidate(role: Any) -> None:
    from common.core.modelset.metadata import invalidate_metadata_payload_cache
    from identity.signal_handler import invalidate_role_user_caches

    invalidate_role_user_caches(role)
    invalidate_metadata_payload_cache()


def current_readonly_field_grants(role: Any) -> dict[str, set[str]]:
    """角色现有的只读字段授权：``{权限点主键: {字段主键}}``（仅已有只读关系的权限点）。"""
    current: dict[str, set[str]] = {}
    rows = FieldPermission.readonly_field.through.objects.filter(fieldpermission__role=role).values_list(
        "fieldpermission__menu_id", "modellabelfield_id"
    )
    for menu_id, field_id in rows:
        current.setdefault(str(menu_id), set()).add(str(field_id))
    return current


def _sync_readonly_fields(role: Any, target_readonly: dict[str, set[str]]) -> bool:
    """只读字段关系差量写入：按 (权限点, 字段) 增删，未变化关系不重写。"""
    through = FieldPermission.readonly_field.through
    current = current_readonly_field_grants(role)
    changed = False
    for menu in set(current) | set(target_readonly):
        existing = current.get(menu, set())
        desired = target_readonly.get(menu, set())
        stale = existing - desired
        if stale:
            through.objects.filter(fieldpermission_id=_row_pk(role, menu), modellabelfield_id__in=stale).delete()
            changed = True
        additions = desired - existing
        if additions:
            through.objects.bulk_create(
                [through(fieldpermission_id=_row_pk(role, menu), modellabelfield_id=pk) for pk in additions]
            )
            changed = True
    return changed


def sync_role_field_permissions(role: Any, fields: Any, readonly_fields: Any = None) -> bool:
    """把角色的字段授权同步成 ``{权限点主键: [字段主键]}``；返回是否发生写入。

    调用方负责校验引用的权限点 / 字段存在（:meth:`RoleSerializer._validate_field_refs`）。
    未变化的授权行与字段关系不写库——行主键、创建时间、创建人保持不变。

    ``readonly_fields`` 为 ``None`` 时不触碰只读字段关系（兼容旧调用方）；为字典时按
    同一差量口径替换只读集合，且仅保留「可见白名单（``fields``）内的权限点与字段」
    （只读只对可见字段生效；不在白名单内的项静默收敛，不落库）。
    """
    target = {menu: set(field_pks) for menu, field_pks in normalize_field_grants(fields).items()}
    current = current_field_grants(role)
    through = FieldPermission.field.through
    changed = False

    removed = [menu for menu in current if menu not in target]
    if removed:
        FieldPermission.objects.filter(role=role, menu_id__in=removed).delete()
        changed = True

    new_rows = []
    for menu in (menu for menu in target if menu not in current):
        row = FieldPermission(pk=_row_pk(role, menu), role=role, menu_id=menu)
        # 批量写入不经 pre_save 信号：审计字段（创建人 / 修改人 / 归属部门）按同一逻辑补齐
        on_create_set_creator(sender=FieldPermission, instance=row)
        on_update_set_modifier(sender=FieldPermission, instance=row)
        new_rows.append(row)
    if new_rows:
        FieldPermission.objects.bulk_create(new_rows)
        changed = True

    additions = []
    for menu, field_pks in target.items():
        stale = current.get(menu, set()) - field_pks
        if stale:
            through.objects.filter(fieldpermission_id=_row_pk(role, menu), modellabelfield_id__in=stale).delete()
            changed = True
        additions += [
            through(fieldpermission_id=_row_pk(role, menu), modellabelfield_id=pk)
            for pk in field_pks - current.get(menu, set())
        ]
    if additions:
        through.objects.bulk_create(additions)
        changed = True

    if readonly_fields is not None:
        normalized_readonly: dict[str, set[str]] = {}
        for menu, readonly_pks in normalize_field_grants(readonly_fields).items():
            effective = target.get(menu, set()) & set(readonly_pks)
            if effective:
                normalized_readonly[menu] = effective
        if _sync_readonly_fields(role, normalized_readonly):
            changed = True

    if changed:
        _invalidate(role)
    return changed
