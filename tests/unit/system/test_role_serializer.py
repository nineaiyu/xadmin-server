# -*- coding: utf-8 -*-
"""identity/serializers/role.py FieldPermissionSerializer / RoleSerializer 单元测试。

验证字段权限的序列化/反序列化、RoleSerializer.save_fields 建立关系、update
替换旧关系，以及 get_field 输出的 {menu: [field,...]} 结构。
"""

import pytest

from identity.models import UserRole
from identity.serializers.role import FieldPermissionSerializer, RoleSerializer
from system.models import FieldPermission, Menu, ModelLabelField

pytestmark = pytest.mark.django_db


@pytest.fixture
def field_tree(db):
    """返回 (parent, [children])，模拟某个模型的字段标签树。"""

    def _build(model="demo.book"):
        parent = ModelLabelField.objects.create(name=model, label="Book", field_type=ModelLabelField.FieldChoices.ROLE)
        children = [
            ModelLabelField.objects.create(name=n, label=n, parent=parent, field_type=ModelLabelField.FieldChoices.ROLE)
            for n in ["pk", "name", "isbn"]
        ]
        return parent, children

    return _build


class TestFieldPermissionSerializer:
    def test_serialize_field_permission(self, role, menu_factory, field_tree):
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(*children)
        fp.readonly_field.add(children[1])

        data = FieldPermissionSerializer(fp, ignore_field_permission=True).data
        assert set(data.keys()) == {"pk", "role", "menu", "field", "readonly_field"}
        assert data["role"]["pk"] == role.pk
        assert data["menu"]["pk"] == menu.pk
        assert {item["pk"] for item in data["field"]} == {c.pk for c in children}
        assert {item["pk"] for item in data["readonly_field"]} == {children[1].pk}

    def test_deserialize_creates_field_permission(self, role, menu_factory, field_tree):
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        serializer = FieldPermissionSerializer(
            data={
                "role": role.pk,
                "menu": menu.pk,
                "field": [c.pk for c in children],
                "readonly_field": [children[2].pk],
            }
        )
        assert serializer.is_valid(), serializer.errors
        fp = serializer.save()
        assert FieldPermission.objects.filter(role=role, menu=menu).exists()
        assert set(fp.field.values_list("pk", flat=True)) == {c.pk for c in children}
        assert set(fp.readonly_field.values_list("pk", flat=True)) == {children[2].pk}


class TestRoleSerializer:
    def test_validate_menu_expands_descendants_and_ancestors(self, menu_factory):
        """只提交页面键：向下展开权限点、向上补齐目录，父链完整才进导航树。"""
        root = menu_factory("系统管理", menu_type=Menu.MenuChoices.DIRECTORY)
        group = menu_factory("组织与权限", menu_type=Menu.MenuChoices.DIRECTORY, parent=root)
        page = menu_factory("用户管理", menu_type=Menu.MenuChoices.MENU, parent=group)
        perm = menu_factory("list:SystemUser", path="api/identity/user$", method="GET", parent=page)

        result = RoleSerializer().validate_menu([page])
        assert {menu.pk for menu in result} == {root.pk, group.pk, page.pk, perm.pk}

    def test_validate_menu_does_not_expand_selected_ancestor_siblings(self, menu_factory):
        """选中权限点并携带祖先目录提交：不得把祖先目录展开成整棵子树。

        前端授权树提交的 menu 含祖先目录（展示父链完整），若后端继续把祖先当
        「整目录勾选」展开，勾选单个权限点会静默授予父目录下所有兄弟菜单。
        """
        root = menu_factory("系统管理", menu_type=Menu.MenuChoices.DIRECTORY)
        group = menu_factory("组织与权限", menu_type=Menu.MenuChoices.DIRECTORY, parent=root)
        page = menu_factory("用户管理", menu_type=Menu.MenuChoices.MENU, parent=group)
        perm = menu_factory("list:SystemUser", path="api/identity/user$", method="GET", parent=page)
        sibling_page = menu_factory("岗位管理", menu_type=Menu.MenuChoices.MENU, parent=group)
        sibling_perm = menu_factory("list:SystemPost", path="api/identity/posts$", method="GET", parent=sibling_page)
        sibling_root = menu_factory("演示模块", menu_type=Menu.MenuChoices.DIRECTORY)
        sibling_root_page = menu_factory("书籍管理", menu_type=Menu.MenuChoices.MENU, parent=sibling_root)

        result = RoleSerializer().validate_menu([root, group, page, perm])
        result_pks = {menu.pk for menu in result}
        assert result_pks == {root.pk, group.pk, page.pk, perm.pk}
        assert sibling_perm.pk not in result_pks
        assert sibling_page.pk not in result_pks
        assert sibling_root_page.pk not in result_pks

    def test_save_fields_builds_field_permission(self, role, menu_factory, field_tree):
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        RoleSerializer().save_fields({str(menu.pk): [children[0].pk]}, role)
        fp = FieldPermission.objects.get(role=role, menu=menu)
        assert set(fp.field.values_list("pk", flat=True)) == {children[0].pk}

    def test_get_field_returns_menu_field_structure(self, role, menu_factory, field_tree):
        """get_field 输出 {menuPk: [fieldPk]} 结构，pk 一律为纯字符串。

        前端授权树回显（treeKeys.ts 合成键）依赖该契约：键是菜单 pk 字符串、
        值是字段 pk 字符串列表；出现 dict 形态（{'pk':...}）会导致勾选回显全丢。
        """
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(*children)

        data = RoleSerializer().get_field(role)
        assert isinstance(data, dict)
        assert set(data.keys()) == {str(menu.pk)}
        value = data[str(menu.pk)]
        assert isinstance(value, list)
        assert set(value) == {str(c.pk) for c in children}

    def test_create_with_fields_creates_field_permissions(self, menu_factory, field_tree):
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        serializer = RoleSerializer(
            data={"name": "编辑", "code": "editor", "fields": {str(menu.pk): [c.pk for c in children]}}
        )
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        assert UserRole.objects.filter(pk=role.pk).exists()
        fp = FieldPermission.objects.get(role=role, menu=menu)
        assert set(fp.field.values_list("pk", flat=True)) == {c.pk for c in children}

    def test_update_replaces_old_field_permissions(self, role, menu_factory, field_tree):
        menu1 = menu_factory("menu1", menu_type=Menu.MenuChoices.MENU)
        menu2 = menu_factory("menu2", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        init = FieldPermissionSerializer(data={"role": role.pk, "menu": menu1.pk, "field": [children[0].pk]})
        assert init.is_valid(), init.errors
        init.save()
        assert FieldPermission.objects.filter(role=role, menu=menu1).exists()

        serializer = RoleSerializer(instance=role, data={"fields": {str(menu2.pk): [children[1].pk]}}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        # 旧关系被清空，仅保留新的 menu2 关系
        assert not FieldPermission.objects.filter(role=role, menu=menu1).exists()
        fp = FieldPermission.objects.get(role=role, menu=menu2)
        assert {children[1].pk} == set(fp.field.values_list("pk", flat=True))

    def test_update_with_empty_fields_clears_grants(self, role, menu_factory, field_tree):
        """显式提交 fields={} 必须清空字段白名单（前端撤销授权的唯一通道）。"""
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(children[0])

        serializer = RoleSerializer(instance=role, data={"fields": {}}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        assert not FieldPermission.objects.filter(role=role).exists()

    def test_update_without_fields_key_keeps_grants(self, role, menu_factory, field_tree):
        """未提交 fields 键（只改名称等）保留既有字段授权，不因空默认值误清空。"""
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(children[0])

        serializer = RoleSerializer(instance=role, data={"name": "改名不碰字段"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        kept = FieldPermission.objects.get(role=role, menu=menu)
        assert set(kept.field.values_list("pk", flat=True)) == {children[0].pk}

    def test_update_with_unchanged_fields_keeps_rows(self, role, menu_factory, field_tree):
        """提交与库内一致的字段字典不重建关系行（避免每次保存都制造删除/新增）。"""
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        _, children = field_tree()
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(*children[:2])

        serializer = RoleSerializer(
            instance=role, data={"fields": {str(menu.pk): [children[1].pk, children[0].pk]}}, partial=True
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        kept = FieldPermission.objects.get(role=role, menu=menu)
        assert kept.pk == fp.pk
        assert set(kept.field.values_list("pk", flat=True)) == {children[0].pk, children[1].pk}
