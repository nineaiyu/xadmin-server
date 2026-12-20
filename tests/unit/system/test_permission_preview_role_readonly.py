# -*- coding: utf-8 -*-
"""权限预览增量 6 守护：角色维度数据权限 / 字段只读维度 / 角色预览数据权限。"""

import pytest

from common.core.permission_field import get_user_field_queryset_for_menus, get_user_readonly_fields_for_menus
from identity.models import UserRole
from system.models import DataPermission, FieldPermission, Menu, ModelLabelField
from system.services.permission_preview import (
    decode_data_permission,
    get_role_preview,
    get_user_data_permissions,
    get_user_field_matrix,
    run_field_trial,
)

pytestmark = pytest.mark.django_db


def make_own_grant(name="角色规则", field="admin"):
    return DataPermission.objects.create(
        name=name,
        rules=[{"table": "demo.book", "field": field, "type": "value.user.id", "value": "*", "match": "exact"}],
    )


@pytest.fixture
def field_tree():
    parent = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    fields = {
        name: ModelLabelField.objects.create(
            name=name, label=f"标签{name}", parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        for name in ("name", "isbn", "author")
    }
    return parent, fields


class TestUserRoleGrants:
    def test_role_only_grant_lists_role_and_sets_has_any_grant(self, normal_user, role):
        grant = make_own_grant()
        role.rules.add(grant)

        result = get_user_data_permissions(normal_user)

        assert result["personal"] == []
        assert result["dept_chain"] == []
        assert len(result["role_grants"]) == 1
        item = result["role_grants"][0]
        assert set(item) == {"role", "effective", "permissions"}
        assert item["role"] == {"pk": str(role.pk), "name": role.name, "code": role.code}
        assert item["effective"] is True
        assert len(item["permissions"]) == 1
        assert result["has_any_grant"] is True

    def test_role_grant_decoded_shape_and_role_subject(self, normal_user, role):
        grant = make_own_grant()
        role.rules.add(grant)

        permission = get_user_data_permissions(normal_user)["role_grants"][0]["permissions"][0]

        expected = decode_data_permission(grant, None, subject="role")
        assert permission == expected
        assert set(permission) == {
            "pk",
            "name",
            "is_active",
            "mode_type",
            "menus",
            "menu_scoped",
            "rules",
            "rule_text",
        }
        assert permission["pk"] == str(grant.pk)
        assert permission["is_active"] is True
        assert permission["menus"] == []
        assert permission["menu_scoped"] is False
        rule = permission["rules"][0]
        assert rule["type_text"] == "目标用户本人"
        # 角色维度注入类文案主语是「角色成员」，不依赖具体目标用户
        assert rule["value_text"] == "角色成员本人（各自）"

    def test_role_mounted_on_active_dept_is_effective(self, normal_user, role, dept):
        normal_user.roles.remove(role)
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        dept.roles.add(role)
        role.rules.add(make_own_grant())

        result = get_user_data_permissions(normal_user)

        assert len(result["role_grants"]) == 1
        assert result["role_grants"][0]["effective"] is True
        assert result["has_any_grant"] is True

    def test_inactive_dept_mounted_role_ineffective_but_listed(self, normal_user, role, dept):
        normal_user.roles.remove(role)
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        dept.roles.add(role)
        role.rules.add(make_own_grant())
        dept.is_active = False
        dept.save(update_fields=["is_active"])

        result = get_user_data_permissions(normal_user)

        assert len(result["role_grants"]) == 1
        item = result["role_grants"][0]
        assert item["effective"] is False
        assert len(item["permissions"]) == 1
        assert result["has_any_grant"] is False

    def test_inactive_role_ineffective_but_listed(self, normal_user, role):
        role.rules.add(make_own_grant())
        role.is_active = False
        role.save(update_fields=["is_active"])

        result = get_user_data_permissions(normal_user)

        assert len(result["role_grants"]) == 1
        item = result["role_grants"][0]
        assert item["effective"] is False
        assert len(item["permissions"]) == 1
        assert result["has_any_grant"] is False

    def test_deleted_role_not_listed(self, normal_user, role):
        role.rules.add(make_own_grant())
        role.delete()

        result = get_user_data_permissions(normal_user)

        assert result["role_grants"] == []
        assert result["has_any_grant"] is False

    def test_direct_and_dept_mounted_same_role_dedupes(self, normal_user, role, dept):
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        dept.roles.add(role)
        role.rules.add(make_own_grant())
        dept.is_active = False
        dept.save(update_fields=["is_active"])

        result = get_user_data_permissions(normal_user)

        assert len(result["role_grants"]) == 1
        assert result["role_grants"][0]["effective"] is True
        assert result["has_any_grant"] is True

    def test_role_grants_coexist_with_personal_and_dept(self, normal_user, role, dept):
        role.rules.add(make_own_grant("角色规则"))
        normal_user.rules.add(make_own_grant("个人规则"))
        dept.rules.add(make_own_grant("部门规则"))
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])

        result = get_user_data_permissions(normal_user)

        assert [item["name"] for item in result["personal"]] == ["个人规则"]
        assert [item["name"] for item in result["dept_chain"][0]["permissions"]] == ["部门规则"]
        assert [item["name"] for item in result["role_grants"][0]["permissions"]] == ["角色规则"]
        assert result["has_any_grant"] is True

    def test_role_without_grants_outputs_empty_list(self, normal_user, role):
        result = get_user_data_permissions(normal_user)

        assert "role_grants" in result
        assert result["role_grants"] == []
        assert result["has_any_grant"] is False

    def test_inactive_data_permission_not_listed(self, normal_user, role):
        grant = DataPermission.objects.create(
            name="停用规则",
            rules=[{"table": "demo.book", "field": "admin", "type": "value.user.id", "value": "*", "match": "exact"}],
            is_active=False,
        )
        role.rules.add(grant)

        result = get_user_data_permissions(normal_user)

        assert result["role_grants"] == []
        assert result["has_any_grant"] is False

    def test_role_menu_scoped_grant_not_general_effective(self, normal_user, role, menu_factory):
        grant = make_own_grant("菜单绑定规则")
        grant.menu.add(menu_factory(name="书籍列表", menu_type=Menu.MenuChoices.MENU))
        role.rules.add(grant)

        result = get_user_data_permissions(normal_user)

        item = result["role_grants"][0]
        assert item["effective"] is True
        assert item["permissions"][0]["menu_scoped"] is True
        assert result["has_any_grant"] is False

        role.rules.add(make_own_grant("通用规则"))
        updated = get_user_data_permissions(normal_user)
        assert len(updated["role_grants"][0]["permissions"]) == 2
        assert updated["has_any_grant"] is True


class TestFieldMatrixReadonly:
    @staticmethod
    def _grant(role, menu, visible, readonly=()):
        fp = FieldPermission.objects.create(role=role, menu=menu)
        if visible:
            fp.field.add(*visible)
        if readonly:
            fp.readonly_field.add(*readonly)
        return fp

    def test_readonly_fields_intersect_visible_whitelist(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("菜单", menu_type=Menu.MenuChoices.MENU)
        self._grant(role, menu, [fields["name"], fields["isbn"]], [fields["name"], fields["author"]])

        rows = get_user_field_matrix(normal_user)

        assert len(rows) == 1
        row = rows[0]
        assert row["model"] == "demo.book"
        assert set(row["fields"]) == {"name", "isbn"}
        # 只读字段必须是可见白名单子集，顺序跟随 fields
        assert row["readonly_fields"] == ["name"]
        assert set(row["readonly_fields"]) <= set(row["fields"])
        assert [name for name in row["fields"] if name in row["readonly_fields"]] == row["readonly_fields"]
        # 与运行时权限束同源
        assert get_user_field_queryset_for_menus(normal_user, [menu.pk]) == {"demo.book": {"name", "isbn"}}
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": {"name"}}

    def test_no_readonly_outputs_empty_list(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("菜单", menu_type=Menu.MenuChoices.MENU)
        self._grant(role, menu, [fields["name"]])

        rows = get_user_field_matrix(normal_user)

        assert rows[0]["fields"] == ["name"]
        assert rows[0]["readonly_fields"] == []

    def test_readonly_only_outside_visible_whitelist_dropped(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("菜单", menu_type=Menu.MenuChoices.MENU)
        self._grant(role, menu, [fields["name"]], [fields["isbn"]])

        rows = get_user_field_matrix(normal_user)

        assert rows[0]["fields"] == ["name"]
        assert rows[0]["readonly_fields"] == []

    def test_multi_role_union_matches_bundle(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        second_role = UserRole.objects.create(name="第二角色", code="second")
        normal_user.roles.add(second_role)
        menu = menu_factory("共享菜单", menu_type=Menu.MenuChoices.MENU)
        self._grant(role, menu, [fields["name"], fields["isbn"]], [fields["name"]])
        self._grant(second_role, menu, [fields["isbn"], fields["author"]], [fields["author"]])

        rows = get_user_field_matrix(normal_user)

        visible = set().union(*(set(row["fields"]) for row in rows))
        readonly = set().union(*(set(row["readonly_fields"]) for row in rows))
        assert visible == {"name", "isbn", "author"}
        assert readonly == {"name", "author"}
        assert get_user_field_queryset_for_menus(normal_user, [menu.pk]) == {"demo.book": visible}
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": readonly}


class TestFieldTrialReadonly:
    @staticmethod
    def _setup_trial_menu(role, menu_factory, model_field, visible, readonly=()):
        menu = menu_factory("字段试算菜单", menu_type=Menu.MenuChoices.MENU)
        menu.model.add(model_field)
        role.menu.add(menu)
        fp = FieldPermission.objects.create(role=role, menu=menu)
        if visible:
            fp.field.add(*visible)
        if readonly:
            fp.readonly_field.add(*readonly)
        return menu

    def test_trial_model_includes_readonly_fields_in_field_order(self, normal_user, role, menu_factory, field_tree):
        model_field, fields = field_tree
        menu = self._setup_trial_menu(
            role,
            menu_factory,
            model_field,
            [fields["name"], fields["isbn"], fields["author"]],
            [fields["isbn"], fields["name"]],
        )

        result = run_field_trial(normal_user, menu.pk)

        item = result["models"][0]
        assert item["model"] == "demo.book"
        assert set(item["fields"]) == {"name", "isbn", "author"}
        assert set(item["readonly_fields"]) == {"name", "isbn"}
        # 只读字段是可见字段子集，顺序跟随 fields
        assert item["readonly_fields"] == [name for name in item["fields"] if name in {"name", "isbn"}]

    def test_trial_readonly_outside_visible_whitelist_filtered(self, normal_user, role, menu_factory, field_tree):
        model_field, fields = field_tree
        menu = self._setup_trial_menu(role, menu_factory, model_field, [fields["name"]], [fields["isbn"]])

        result = run_field_trial(normal_user, menu.pk)

        item = result["models"][0]
        assert set(item["fields"]) == {"name"}
        assert item["readonly_fields"] == []

    def test_trial_no_readonly_outputs_empty_list(self, normal_user, role, menu_factory, field_tree):
        model_field, fields = field_tree
        menu = self._setup_trial_menu(role, menu_factory, model_field, [fields["name"]])

        result = run_field_trial(normal_user, menu.pk)

        item = result["models"][0]
        assert item["fields"] == ["name"]
        assert item["readonly_fields"] == []

    def test_trial_draft_added_field_is_not_readonly(self, normal_user, role, menu_factory, field_tree):
        model_field, fields = field_tree
        menu = self._setup_trial_menu(
            role,
            menu_factory,
            model_field,
            [fields["name"]],
            [fields["name"], fields["isbn"]],
        )

        result = run_field_trial(normal_user, menu.pk, draft={"fields": {"demo.book": ["isbn"]}})

        item = result["models"][0]
        assert set(item["fields"]) == {"name", "isbn"}
        assert item["draft_fields"] == ["isbn"]
        # draft 只模拟白名单：草稿新增字段不因 readonly_field 残留记录变成只读
        assert item["readonly_fields"] == ["name"]


class TestRolePreviewDataPermissions:
    def test_role_preview_lists_active_data_permissions(self, role, superuser, menu_factory):
        active = make_own_grant("启用角色规则")
        active.menu.add(menu_factory(name="角色菜单", menu_type=Menu.MenuChoices.MENU))
        inactive = DataPermission.objects.create(
            name="停用角色规则",
            rules=[{"table": "demo.book", "field": "admin", "type": "value.all", "value": "*", "match": "all"}],
            is_active=False,
        )
        role.rules.add(active, inactive)

        result = get_role_preview(role, superuser)

        assert set(result) == {"role", "menu_tree", "data_permissions", "field_permissions", "users"}
        assert len(result["data_permissions"]) == 1
        permission = result["data_permissions"][0]
        assert permission["pk"] == str(active.pk)
        assert permission["name"] == "启用角色规则"
        assert permission["menu_scoped"] is True
        assert permission["rules"][0]["value_text"] == "角色成员本人（各自）"

    def test_role_preview_empty_data_permissions(self, role, superuser):
        result = get_role_preview(role, superuser)

        assert result["data_permissions"] == []
        assert result["field_permissions"] == []
        assert result["menu_tree"] == []
