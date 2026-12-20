# -*- coding: utf-8 -*-
"""UserRole 承载数据权限（「增量 6」Part 1）守护测试。

覆盖：模型 M2M、授权池 OR 合并（角色 / 部门角色 / 个人）、角色停用 / 删除 /
解绑即时失效、权限束不受影响、m2m 信号、RoleSerializer 的 rules 读写口径。
"""

import pytest
from django.core.cache import cache

from common.core import filter as core_filter
from common.core import permission_version
from common.core.filter import get_filter_queryset
from common.core.permission import get_user_permission
from common.core.permission_field import get_user_field_queryset_for_menus
from demo.models import Book
from identity.models import UserRole
from identity.serializers.role import ListRoleSerializer, RoleSerializer
from system.models import DataPermission, Menu

pytestmark = pytest.mark.django_db


@pytest.fixture
def books(superuser, normal_user):
    def _make(name, isbn, owner):
        return Book.objects.create(name=name, isbn=isbn, author=isbn, admin=owner, admin2=owner)

    return (
        _make("A", "i1", superuser),
        _make("B", "i2", superuser),
        _make("C", "i3", normal_user),
    )


def make_grant(name, rules, mode=DataPermission.ModeChoices.OR):
    return DataPermission.objects.create(name=name, rules=rules, mode_type=mode)


def own_rule(field="admin"):
    return {"table": "demo.book", "field": field, "type": "value.user.id", "value": "*", "match": "exact"}


def all_rule():
    return {"table": "demo.book", "field": "admin", "type": "value.all", "value": "*", "match": "all"}


class TestUserRoleRulesModel:
    def test_role_rules_binds_data_permission(self, role):
        field = UserRole._meta.get_field("rules")
        assert field.related_model is DataPermission
        grant = make_grant("role-own", [own_rule()])
        role.rules.add(grant)
        assert list(role.rules.all()) == [grant]
        assert list(grant.userrole_set.all()) == [role]


class TestRoleDataPermissionGrants:
    def test_role_grant_applies_to_member(self, role, normal_user, books):
        grant = make_grant("role-own", [own_rule()])
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

        role.rules.add(grant)

        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]

    def test_role_grant_unions_with_personal_grant(self, role, normal_user, superuser, books):
        normal_user.rules.add(make_grant("personal-own", [own_rule()]))
        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]

        role_grant = make_grant(
            "role-super-books",
            [
                {
                    "table": "demo.book",
                    "field": "admin",
                    "type": "value.table.user.ids",
                    "value": f'[{{"pk": {superuser.pk}}}]',
                    "match": "exact",
                }
            ],
        )
        role.rules.add(role_grant)

        assert set(get_filter_queryset(Book.objects.all(), normal_user)) == set(books)

    def test_dept_mounted_role_grant_applies_to_dept_members(self, dept, role, normal_user, books):
        normal_user.roles.remove(role)
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        dept.roles.add(role)
        role.rules.add(make_grant("role-own", [own_rule()]))

        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]

        dept.is_active = False
        dept.save(update_fields=["is_active"])
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

    def test_role_unbind_invalidates_warm_grants(self, role, normal_user, books):
        grant = make_grant("role-own", [own_rule()])
        role.rules.add(grant)
        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]

        role.rules.remove(grant)

        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

    def test_role_clear_invalidates_warm_grants(self, role, normal_user, books):
        role.rules.add(make_grant("role-all", [all_rule()]))
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 3

        role.rules.clear()

        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

    def test_role_inactive_and_delete_invalidate_grants(self, role, normal_user, books):
        role.rules.add(make_grant("role-own", [own_rule()]))
        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]

        role.is_active = False
        role.save(update_fields=["is_active"])
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

        role.is_active = True
        role.save(update_fields=["is_active"])
        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]

        role.delete()
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

    def test_role_rules_m2m_flips_grants_version_but_not_permission_bundle(self, role, normal_user, menu_factory):
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        grant = make_grant("role-own", [own_rule()])
        bundle_before = get_user_permission(normal_user, "GET")
        fields_before = get_user_field_queryset_for_menus(normal_user, [menu.pk])
        signature_before = permission_version.signature(normal_user.pk)
        core_filter._grants_cache_version()  # 确保版本键已初始化
        version_before = cache.get(core_filter._grants_version_key())

        role.rules.add(grant)

        assert cache.get(core_filter._grants_version_key()) != version_before
        assert permission_version.signature(normal_user.pk) == signature_before
        assert get_user_permission(normal_user, "GET") == bundle_before
        assert get_user_field_queryset_for_menus(normal_user, [menu.pk]) == fields_before

    def test_role_rules_m2m_signal_fires_for_all_edit_paths(self, role, monkeypatch):
        calls: list[int] = []
        monkeypatch.setattr("identity.signal_handler.invalidate_data_permission_grants_cache", lambda: calls.append(1))
        grant = make_grant("role-signal", [own_rule()])

        role.rules.add(grant)
        assert len(calls) == 1
        role.rules.remove(grant)
        assert len(calls) == 2
        grant.userrole_set.add(role)  # 反向访问器同样失效
        assert len(calls) == 3
        role.rules.clear()
        assert len(calls) == 4

    def test_data_permission_save_invalidates_metadata_payload_cache(self, monkeypatch):
        """数据权限改名/新建后角色表单的 rules choices 元数据必须失效，避免多选缺项。"""
        calls: list[int] = []
        monkeypatch.setattr(
            "common.core.modelset.metadata.invalidate_metadata_payload_cache",
            lambda: calls.append(1),
        )
        grant = make_grant("角色元数据缓存", [own_rule()])
        assert len(calls) == 1
        grant.name = "角色元数据缓存改名"
        grant.save(update_fields=["name"])
        assert len(calls) == 2


class TestRoleSerializerRules:
    def test_create_with_rules(self):
        grant = make_grant("create-rule", [own_rule()])
        serializer = RoleSerializer(data={"name": "规则角色", "code": "rule_role", "fields": {}, "rules": [grant.pk]})
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        assert list(role.rules.all()) == [grant]

    def test_create_without_rules_is_empty(self):
        serializer = RoleSerializer(data={"name": "空规则角色", "code": "empty_rule_role", "fields": {}})
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        assert not role.rules.exists()

    def test_update_rules_add_preserve_clear(self, role):
        grant1 = make_grant("rule-1", [own_rule()])
        grant2 = make_grant("rule-2", [all_rule()])

        serializer = RoleSerializer(instance=role, data={"rules": [grant1.pk]}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert set(role.rules.values_list("pk", flat=True)) == {grant1.pk}

        serializer = RoleSerializer(instance=role, data={"name": "改名保留规则"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert set(role.rules.values_list("pk", flat=True)) == {grant1.pk}

        serializer = RoleSerializer(instance=role, data={"rules": [grant1.pk, grant2.pk]}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert set(role.rules.values_list("pk", flat=True)) == {grant1.pk, grant2.pk}

        serializer = RoleSerializer(instance=role, data={"rules": []}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert not role.rules.exists()

    def test_update_rules_only_keeps_field_permissions(self, role, menu_factory):
        from system.models import FieldPermission, ModelLabelField

        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        parent = ModelLabelField.objects.create(
            name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
        )
        field = ModelLabelField.objects.create(
            name="name", label="name", parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(field)
        grant = make_grant("rule-keep-fields", [own_rule()])

        serializer = RoleSerializer(instance=role, data={"rules": [grant.pk]}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        assert set(fp.field.values_list("pk", flat=True)) == {field.pk}
        assert set(role.rules.values_list("pk", flat=True)) == {grant.pk}

    def test_invalid_rules_rejected(self, role):
        serializer = RoleSerializer(
            instance=role,
            data={"rules": ["00000000-0000-0000-0000-000000000000", "not-a-uuid"]},
            partial=True,
        )
        assert not serializer.is_valid()
        assert "rules" in serializer.errors
        assert not role.rules.exists()

    def test_serialize_rules_and_list_shape(self, role):
        grant = make_grant("rule-shape", [own_rule()])
        role.rules.add(grant)

        data = RoleSerializer(role, ignore_field_permission=True).data
        assert isinstance(data["rules"], list)
        assert str(data["rules"][0]["pk"]) == str(grant.pk)
        assert data["rules"][0]["label"] == "rule-shape"

        list_data = ListRoleSerializer(role, ignore_field_permission=True).data
        assert isinstance(list_data["rules"], list)
        assert str(list_data["rules"][0]["pk"]) == str(grant.pk)
        assert list_data["field_readonly"] == []
        assert "readonly_fields" not in list_data

    def test_api_detail_and_patch_expose_rules(self, auth_client):
        grant = make_grant("api-rule", [own_rule()])
        serializer = RoleSerializer(data={"name": "接口角色", "code": "api_role", "fields": {}, "rules": [grant.pk]})
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        resp = auth_client.get(f"/api/identity/role/{role.pk}")
        assert resp.status_code == 200, resp.data
        assert str(resp.data["data"]["rules"][0]["pk"]) == str(grant.pk)
        assert resp.data["data"]["field_readonly"] == {}

        resp = auth_client.patch(f"/api/identity/role/{role.pk}", {"rules": []}, format="json")
        assert resp.status_code == 200, resp.data
        assert not role.rules.exists()

    def test_request_with_simple_namespace_does_not_break_rules(self, role, normal_user):
        """rules 变更只影响数据权限，不触发用户权限版本翻转（防误挂）。"""
        grant = make_grant("ns-rule", [own_rule()])
        before = permission_version.signature(normal_user.pk)
        role.rules.add(grant)
        assert permission_version.signature(normal_user.pk) == before
