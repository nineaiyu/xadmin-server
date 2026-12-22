# -*- coding: utf-8 -*-
"""角色字段授权差量同步（``identity.services.field_permissions``）。

历史实现「全删重建 + 逐行序列化器保存」：每个权限点触发四次权限版本翻转与四次元数据
失效，行主键（角色-权限点）与创建时间每次重写。本文件守护差量语义：只写变化部分、
未变化的行原样保留、整次保存只失效一次、非法引用在写库前拦截。
"""

from types import SimpleNamespace

import pytest
from redis import Redis
from redis.client import Pipeline
from rest_framework import serializers

from common.core.permission import get_user_permission
from common.core.permission_field import get_user_field_queryset_for_menus
from common.local import set_current_request
from identity.serializers.role import RoleSerializer
from identity.services.field_permissions import (
    current_field_grants,
    normalize_field_grants,
    sync_role_field_permissions,
)
from system.models import FieldPermission, Menu, ModelLabelField

pytestmark = pytest.mark.django_db


@pytest.fixture
def redis_commands(monkeypatch):
    """记录期间发出的 Redis 命令名（含管线内排队的命令）。"""
    calls: list[str] = []

    def _record(name: str) -> None:
        calls.append(str(name).split(" ", 1)[0].upper() if name else "")

    original_execute = Redis.execute_command
    original_pipeline = Pipeline.execute_command

    def _execute(self, *args, **kwargs):
        if args:
            _record(args[0])
        return original_execute(self, *args, **kwargs)

    def _pipeline_execute(self, *args, **kwargs):
        if args:
            _record(args[0])
        return original_pipeline(self, *args, **kwargs)

    monkeypatch.setattr(Redis, "execute_command", _execute)
    monkeypatch.setattr(Pipeline, "execute_command", _pipeline_execute)
    return calls


@pytest.fixture
def field_tree(db):
    parent = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    fields = [
        ModelLabelField.objects.create(
            name=name, label=name, parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        for name in ("pk", "name", "isbn", "author", "price")
    ]
    return parent, fields


class TestDiffSync:
    def test_writes_only_changed_rows(self, role, menu_factory, field_tree):
        _, fields = field_tree
        m1, m2, m3 = (menu_factory(f"m{index}", menu_type=Menu.MenuChoices.PERMISSION) for index in range(3))
        sync_role_field_permissions(role, {str(m1.pk): [fields[0].pk, fields[1].pk], str(m2.pk): [fields[2].pk]})
        keep = FieldPermission.objects.get(role=role, menu=m1)
        keep_created = keep.created_time

        changed = sync_role_field_permissions(
            role, {str(m1.pk): [fields[0].pk, fields[3].pk], str(m3.pk): [fields[4].pk]}
        )

        assert changed is True
        assert current_field_grants(role) == {
            str(m1.pk): {str(fields[0].pk), str(fields[3].pk)},
            str(m3.pk): {str(fields[4].pk)},
        }
        assert not FieldPermission.objects.filter(role=role, menu=m2).exists()
        kept = FieldPermission.objects.get(role=role, menu=m1)
        assert kept.pk == keep.pk and kept.created_time == keep_created  # 未变部分不重写

    def test_unchanged_target_is_noop(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("m0", menu_type=Menu.MenuChoices.PERMISSION)
        target = {str(menu.pk): [fields[0].pk, fields[1].pk]}
        sync_role_field_permissions(role, target)
        row = FieldPermission.objects.get(role=role, menu=menu)

        assert sync_role_field_permissions(role, {str(menu.pk): list(reversed(target[str(menu.pk)]))}) is False
        assert FieldPermission.objects.get(role=role, menu=menu).pk == row.pk

    def test_empty_field_list_creates_empty_row(self, role, menu_factory):
        """显式提交空列表的权限点建空白名单行（与历史写入同形；运行期按零字段 fail-closed）。"""
        menu = menu_factory("m0", menu_type=Menu.MenuChoices.PERMISSION)
        assert sync_role_field_permissions(role, {str(menu.pk): []}) is True
        assert current_field_grants(role) == {str(menu.pk): set()}

    def test_empty_target_clears_all_rows(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("m0", menu_type=Menu.MenuChoices.PERMISSION)
        sync_role_field_permissions(role, {str(menu.pk): [fields[0].pk]})
        assert sync_role_field_permissions(role, {}) is True
        assert not FieldPermission.objects.filter(role=role).exists()

    def test_single_invalidation_per_save(self, role, normal_user, menu_factory, field_tree, redis_commands):
        """一次保存 5 个权限点的字段授权：角色成员权限版本只翻转一次（历史 5 行 × 2 信号）。"""
        _, fields = field_tree
        normal_user.roles.add(role)
        get_user_permission(normal_user, "GET")  # 预热权限束
        target = {
            str(menu_factory(f"m{index}", menu_type=Menu.MenuChoices.PERMISSION).pk): [fields[index].pk]
            for index in range(5)
        }
        redis_commands.clear()

        assert sync_role_field_permissions(role, target) is True

        mutation = [name for name in redis_commands if name in ("SET", "INCR", "INCRBY", "DEL")]
        assert mutation.count("INCRBY") == 1, redis_commands  # 用户版本翻转一次
        assert all(name != "SCAN" for name in redis_commands)

    def test_bulk_created_rows_get_audit_fields(self, role, superuser, menu_factory, field_tree):
        """批量写入绕过 pre_save 信号：创建人 / 修改人仍按请求用户补齐（与逐行保存同口径）。"""
        _, fields = field_tree
        menu = menu_factory("m0", menu_type=Menu.MenuChoices.PERMISSION)
        set_current_request(SimpleNamespace(user=superuser))
        try:
            sync_role_field_permissions(role, {str(menu.pk): [fields[0].pk]})
        finally:
            set_current_request(None)
        row = FieldPermission.objects.get(role=role, menu=menu)
        assert row.creator_id == superuser.pk
        assert row.modifier_id == superuser.pk


class TestSerializerIntegration:
    def test_update_validates_refs_before_writing(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("m0", menu_type=Menu.MenuChoices.PERMISSION)
        for bad, key in (("not-a-menu", "menu"), ("00000000-0000-0000-0000-000000000000", "menu")):
            serializer = RoleSerializer(instance=role, data={"fields": {bad: [fields[0].pk]}}, partial=True)
            assert serializer.is_valid(), serializer.errors
            with pytest.raises(serializers.ValidationError) as excinfo:
                serializer.save()
            assert key in excinfo.value.detail
        serializer = RoleSerializer(instance=role, data={"fields": {str(menu.pk): ["not-a-field"]}}, partial=True)
        assert serializer.is_valid(), serializer.errors
        with pytest.raises(serializers.ValidationError) as excinfo:
            serializer.save()
        assert "field" in excinfo.value.detail
        assert not FieldPermission.objects.filter(role=role).exists()

    def test_update_with_changed_fields_replaces_grants(self, role, menu_factory, field_tree):
        _, fields = field_tree
        m1, m2 = (menu_factory(f"m{index}", menu_type=Menu.MenuChoices.PERMISSION) for index in range(2))
        sync_role_field_permissions(role, {str(m1.pk): [fields[0].pk]})

        serializer = RoleSerializer(
            instance=role, data={"fields": {str(m2.pk): [fields[1].pk, fields[2].pk]}}, partial=True
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        assert current_field_grants(role) == {str(m2.pk): {str(fields[1].pk), str(fields[2].pk)}}

    def test_bundle_reflects_new_whitelist_after_sync(self, normal_user, role, menu_factory, field_tree):
        """同步结束后权限束即时失效：改完白名单下一次读取就是新字段集（不靠 TTL）。"""
        _, fields = field_tree
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        normal_user.roles.add(role)
        sync_role_field_permissions(role, {str(menu.pk): [fields[0].pk]})
        assert get_user_field_queryset_for_menus(normal_user, [menu.pk]) == {"demo.book": {fields[0].name}}

        sync_role_field_permissions(role, {str(menu.pk): [fields[1].pk]})

        assert get_user_field_queryset_for_menus(normal_user, [menu.pk]) == {"demo.book": {fields[1].name}}
        assert normalize_field_grants({str(menu.pk): [fields[0].pk]}) == {str(menu.pk): [str(fields[0].pk)]}
