# -*- coding: utf-8 -*-
"""字段只读分级（「增量 6」Part 2）守护测试。

覆盖：FieldPermission.readonly_field 与权限束 readonly_fields（交集语义）、
request.readonly_fields 装载（多权限点并集）、BaseModelSerializer 写侧忽略只读字段
（输出仍含可见字段且值来自数据库；FK / M2M 覆盖；超管 / ignore 豁免）、
RoleSerializer 的 field_readonly / readonly_fields 契约与差量同步 / 失效。
"""

from types import SimpleNamespace

import pytest
from redis import Redis
from redis.client import Pipeline
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from common.core.permission import IsAuthenticated
from common.core.permission_field import (
    build_user_permission_bundle,
    get_user_field_queryset,
    get_user_readonly_field_queryset,
    get_user_readonly_fields_for_menus,
)
from demo.models import Book
from demo.serializers.book import BookSerializer
from identity.serializers.role import RoleSerializer
from identity.services.field_permissions import (
    current_field_grants,
    current_readonly_field_grants,
    sync_role_field_permissions,
)
from server.utils import set_current_request
from system.models import FieldPermission, Menu, ModelLabelField

pytestmark = pytest.mark.django_db

ROLE_URL = "/api/identity/role"


@pytest.fixture
def field_tree():
    parent = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    fields = {
        name: ModelLabelField.objects.create(
            name=name, label=name, parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        for name in ("pk", "name", "isbn", "author", "price")
    }
    return parent, fields


@pytest.fixture
def redis_commands(monkeypatch):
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


def make_request(user, path="/api/demo/book"):
    django_request = APIRequestFactory().get(path)
    force_authenticate(django_request, user=user)
    request = Request(django_request, authenticators=[])
    set_current_request(request)
    return request


def grant_role_fields(role, menu, visible, readonly=()):
    fp = FieldPermission.objects.create(role=role, menu=menu)
    if visible:
        fp.field.add(*visible)
    if readonly:
        fp.readonly_field.add(*readonly)
    return fp


class TestReadonlyFieldModelAndBundle:
    def test_model_m2m(self, role, menu_factory, field_tree):
        _, fields = field_tree
        assert FieldPermission._meta.get_field("readonly_field").related_model is ModelLabelField
        menu = menu_factory("m2m-menu", menu_type=Menu.MenuChoices.MENU)
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.readonly_field.add(fields["name"])
        assert list(fp.readonly_field.all()) == [fields["name"]]

    def test_bundle_readonly_fields_shape_and_intersection(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        grant_role_fields(
            role,
            menu,
            visible=[fields["name"], fields["isbn"]],
            readonly=[fields["name"], fields["author"]],
        )

        bundle = build_user_permission_bundle(normal_user)

        assert bundle["fields"][str(menu.pk)] == {"demo.book": {"name", "isbn"}}
        assert bundle["readonly_fields"] == {str(menu.pk): {"demo.book": {"name"}}}
        assert get_user_field_queryset(normal_user, menu.pk) == {"demo.book": {"name", "isbn"}}
        assert get_user_readonly_field_queryset(normal_user, menu.pk) == {"demo.book": {"name"}}

    def test_readonly_without_visible_fields_is_dropped(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("p", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.readonly_field.add(fields["name"])

        bundle = build_user_permission_bundle(normal_user)

        assert str(menu.pk) not in bundle["fields"]
        assert bundle["readonly_fields"] == {}

    def test_readonly_union_across_menus(self, normal_user, role, menu_factory, field_tree):
        _, fields = field_tree
        m1 = menu_factory("m1", path="api/demo/book$", method="GET")
        m2 = menu_factory("m2", path="api/demo/book$", method="GET")
        role.menu.add(m1, m2)
        grant_role_fields(role, m1, visible=[fields["name"], fields["isbn"]], readonly=[fields["name"]])
        grant_role_fields(role, m2, visible=[fields["name"], fields["isbn"]], readonly=[fields["isbn"]])

        assert get_user_readonly_fields_for_menus(normal_user, [m1.pk]) == {"demo.book": {"name"}}
        assert get_user_readonly_fields_for_menus(normal_user, [m1.pk, m2.pk]) == {"demo.book": {"name", "isbn"}}

    def test_load_field_permission_and_multi_code_union(self, normal_user, role, menu_factory, field_tree, settings):
        _, fields = field_tree
        m1 = menu_factory("list:Book", path="api/demo/book$", method="GET")
        m2 = menu_factory("list:BookAlias", path="api/demo/book$", method="GET")
        role.menu.add(m1, m2)
        grant_role_fields(role, m1, visible=[fields["name"], fields["isbn"]], readonly=[fields["name"]])
        grant_role_fields(role, m2, visible=[fields["name"], fields["isbn"]], readonly=[fields["isbn"]])
        request = SimpleNamespace(user=normal_user, method="GET")

        IsAuthenticated._load_field_permission(request, m1.pk)

        assert request.fields == {"demo.book": {"name", "isbn"}}
        assert request.readonly_fields == {"demo.book": {"name", "isbn"}}

        settings.PERMISSION_FIELD_ENABLED = False
        disabled_request = SimpleNamespace(user=normal_user, method="GET")
        IsAuthenticated._load_field_permission(disabled_request, m1.pk)
        assert not hasattr(disabled_request, "readonly_fields")


class TestSerializerWriteReadonly:
    def _book(self, superuser, author="原作者"):
        return Book.objects.create(name="旧书名", isbn="i-old", author=author, admin=superuser, admin2=superuser)

    @staticmethod
    def _allow_all_users(user):
        from system.models import DataPermission

        user.rules.add(
            DataPermission.objects.create(
                name=f"all-users-{user.pk}",
                rules=[
                    {"table": "identity.userinfo", "field": "id", "type": "value.all", "value": "*", "match": "all"}
                ],
            )
        )

    def test_create_ignores_readonly_submitted_value(self, superuser, normal_user):
        self._allow_all_users(normal_user)
        request = make_request(normal_user)
        request.fields = {"demo.book": {"pk", "name", "isbn", "author", "admin", "admin2"}}
        request.readonly_fields = {"demo.book": {"author"}}

        serializer = BookSerializer(
            data={"name": "新书", "isbn": "i-new", "author": "伪造作者", "admin": superuser.pk, "admin2": superuser.pk}
        )
        assert serializer.is_valid(), serializer.errors
        book = serializer.save()
        book.refresh_from_db()

        assert book.author != "伪造作者"
        assert BookSerializer(book).data["author"] == book.author

    def test_update_ignores_readonly_but_keeps_visible_field(self, superuser, normal_user):
        book = self._book(superuser)
        request = make_request(normal_user)
        request.fields = {"demo.book": {"pk", "name", "isbn", "author"}}
        request.readonly_fields = {"demo.book": {"author"}}

        serializer = BookSerializer(book, data={"name": "新书名", "author": "篡改"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        book.refresh_from_db()

        assert book.name == "新书名"
        assert book.author == "原作者"
        data = BookSerializer(book).data
        assert "author" in data and data["author"] == "原作者"

    def test_fk_and_m2m_readonly_fields_ignored(self, superuser, normal_user):
        book = self._book(superuser)
        request = make_request(normal_user)
        request.fields = {"demo.book": {"pk", "name", "category", "managers"}}
        request.readonly_fields = {"demo.book": {"category", "managers"}}

        serializer = BookSerializer(
            book,
            data={"name": "改名", "category": 2, "managers": [normal_user.pk]},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        book.refresh_from_db()

        assert book.name == "改名"
        assert book.category == Book.CategoryChoices.FICTION
        assert book.managers.count() == 0

    def test_readonly_outside_visible_whitelist_not_exposed(self, superuser, normal_user):
        book = self._book(superuser)
        request = make_request(normal_user)
        request.fields = {"demo.book": {"pk", "name"}}
        request.readonly_fields = {"demo.book": {"name", "author"}}

        serializer = BookSerializer(book)
        assert set(serializer.fields) == {"pk", "name"}
        assert "author" not in BookSerializer(book).data

    def test_serializer_fields_param_can_hide_readonly_field(self, superuser, normal_user):
        book = self._book(superuser)
        request = make_request(normal_user)
        request.fields = {"demo.book": {"pk", "name", "author"}}
        request.readonly_fields = {"demo.book": {"author"}}

        only_name = BookSerializer(book, fields=["name"]).data
        assert "author" not in only_name
        with_author = BookSerializer(book, fields=["name", "author"]).data
        assert with_author["author"] == "原作者"

        serializer = BookSerializer(
            book, data={"name": "仅改书名", "author": "篡改"}, fields=["name", "author"], partial=True
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        book.refresh_from_db()
        assert book.name == "仅改书名"
        assert book.author == "原作者"

    def test_superuser_and_ignore_flag_bypass_readonly(self, superuser, normal_user):
        book = self._book(superuser)
        request = make_request(superuser)
        request.ignore_field_permission = True
        request.readonly_fields = {"demo.book": {"author"}}

        superuser_serializer = BookSerializer(book, data={"author": "超管改"}, partial=True)
        assert superuser_serializer.is_valid(), superuser_serializer.errors
        superuser_serializer.save()
        book.refresh_from_db()
        assert book.author == "超管改"

        second = self._book(superuser, author="第二本作者")
        request = make_request(superuser)
        request.fields = {"demo.book": {"pk", "name", "author"}}
        request.readonly_fields = {"demo.book": {"author"}}
        serializer = BookSerializer(second, data={"author": "豁免改"}, partial=True, ignore_field_permission=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        second.refresh_from_db()
        assert second.author == "豁免改"


class TestRoleSerializerReadonlyContract:
    def test_field_readonly_read_shape(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu1", menu_type=Menu.MenuChoices.MENU)
        menu2 = menu_factory("menu2", menu_type=Menu.MenuChoices.MENU)
        grant_role_fields(role, menu, visible=[fields["name"], fields["isbn"]], readonly=[fields["name"]])
        grant_role_fields(role, menu2, visible=[fields["name"]])

        data = RoleSerializer(role, ignore_field_permission=True).data

        assert data["field_readonly"] == {str(menu.pk): [str(fields["name"].pk)]}
        assert "readonly_fields" not in data

    def test_patch_readonly_add_remove_clear(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        serializer = RoleSerializer(
            instance=role,
            data={"fields": {str(menu.pk): [fields[name].pk for name in ("name", "isbn", "author")]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        row = FieldPermission.objects.get(role=role, menu=menu)
        created = row.created_time

        serializer = RoleSerializer(
            instance=role,
            data={"readonly_fields": {str(menu.pk): [fields["name"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {str(menu.pk): {str(fields["name"].pk)}}
        assert RoleSerializer(role, ignore_field_permission=True).data["field_readonly"] == {
            str(menu.pk): [str(fields["name"].pk)]
        }

        serializer = RoleSerializer(
            instance=role,
            data={"readonly_fields": {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {str(menu.pk): {str(fields["name"].pk), str(fields["isbn"].pk)}}
        kept = FieldPermission.objects.get(role=role, menu=menu)
        assert kept.pk == row.pk and kept.created_time == created

        serializer = RoleSerializer(instance=role, data={"readonly_fields": {str(menu.pk): []}}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {}
        assert set(current_field_grants(role)[str(menu.pk)]) == {
            str(fields[name].pk) for name in ("name", "isbn", "author")
        }

        serializer = RoleSerializer(instance=role, data={"readonly_fields": {}}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {}

    def test_readonly_intersection_and_fields_pruning(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        serializer = RoleSerializer(
            instance=role,
            data={"fields": {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        serializer = RoleSerializer(
            instance=role,
            data={"readonly_fields": {str(menu.pk): [fields["name"].pk, fields["author"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {str(menu.pk): {str(fields["name"].pk)}}

        serializer = RoleSerializer(instance=role, data={"fields": {str(menu.pk): [fields["author"].pk]}}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {}

        serializer = RoleSerializer(
            instance=role,
            data={"readonly_fields": {str(menu.pk): [fields["name"].pk, fields["author"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert current_readonly_field_grants(role) == {str(menu.pk): {str(fields["author"].pk)}}

    def test_create_with_fields_and_readonly(self, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        serializer = RoleSerializer(
            data={
                "name": "带只读角色",
                "code": "readonly_role",
                "fields": {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]},
                "readonly_fields": {str(menu.pk): [fields["name"].pk]},
            }
        )
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        assert current_readonly_field_grants(role) == {str(menu.pk): {str(fields["name"].pk)}}

    def test_create_readonly_without_fields_is_empty(self, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        serializer = RoleSerializer(
            data={
                "name": "仅只读角色",
                "code": "readonly_only",
                "readonly_fields": {str(menu.pk): [fields["name"].pk]},
            }
        )
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        assert current_readonly_field_grants(role) == {}
        assert not FieldPermission.objects.filter(role=role).exists()

    def test_invalid_readonly_refs_rejected(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        for bad, key in (
            ("not-a-menu", "menu"),
            ("00000000-0000-0000-0000-000000000000", "menu"),
        ):
            serializer = RoleSerializer(
                instance=role, data={"readonly_fields": {bad: [fields["name"].pk]}}, partial=True
            )
            assert serializer.is_valid(), serializer.errors
            with pytest.raises(serializers.ValidationError) as excinfo:
                serializer.save()
            assert key in excinfo.value.detail

        serializer = RoleSerializer(
            instance=role, data={"readonly_fields": {str(menu.pk): ["not-a-field"]}}, partial=True
        )
        assert serializer.is_valid(), serializer.errors
        with pytest.raises(serializers.ValidationError) as excinfo:
            serializer.save()
        assert "field" in excinfo.value.detail
        assert current_readonly_field_grants(role) == {}

    def test_readonly_change_refreshes_bundle_immediately(self, role, normal_user, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        normal_user.roles.add(role)
        sync_role_field_permissions(role, {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]})
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {}

        serializer = RoleSerializer(
            instance=role,
            data={"readonly_fields": {str(menu.pk): [fields["name"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": {"name"}}

        fp = FieldPermission.objects.get(role=role, menu=menu)
        fp.readonly_field.add(fields["isbn"])
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": {"name", "isbn"}}
        fp.readonly_field.remove(fields["name"])
        assert get_user_readonly_fields_for_menus(normal_user, [menu.pk]) == {"demo.book": {"isbn"}}

    def test_api_detail_and_patch_readonly(self, auth_client, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        serializer = RoleSerializer(
            data={
                "name": "接口只读角色",
                "code": "api_readonly_role",
                "fields": {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]},
                "readonly_fields": {str(menu.pk): [fields["name"].pk]},
            }
        )
        assert serializer.is_valid(), serializer.errors
        role = serializer.save()

        resp = auth_client.get(f"{ROLE_URL}/{role.pk}")
        assert resp.status_code == 200, resp.data
        assert set(resp.data["data"]["field"][str(menu.pk)]) == {
            str(fields["name"].pk),
            str(fields["isbn"].pk),
        }
        assert resp.data["data"]["field_readonly"] == {str(menu.pk): [str(fields["name"].pk)]}

        resp = auth_client.patch(
            f"{ROLE_URL}/{role.pk}",
            {"readonly_fields": {str(menu.pk): [fields["isbn"].pk]}},
            format="json",
        )
        assert resp.status_code == 200, resp.data
        assert resp.data["data"]["field_readonly"] == {str(menu.pk): [str(fields["isbn"].pk)]}

        resp = auth_client.patch(f"{ROLE_URL}/{role.pk}", {"readonly_fields": {}}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["data"]["field_readonly"] == {}


class TestReadonlyDiffSync:
    def test_service_preserves_when_readonly_none_and_filters_non_visible(self, role, menu_factory, field_tree):
        _, fields = field_tree
        m1 = menu_factory("m1", menu_type=Menu.MenuChoices.MENU)
        m2 = menu_factory("m2", menu_type=Menu.MenuChoices.MENU)
        sync_role_field_permissions(
            role,
            {str(m1.pk): [fields["name"].pk, fields["isbn"].pk]},
            readonly_fields={str(m1.pk): [fields["name"].pk]},
        )
        sync_role_field_permissions(role, {str(m1.pk): [fields["name"].pk, fields["isbn"].pk]})
        assert current_readonly_field_grants(role) == {str(m1.pk): {str(fields["name"].pk)}}

        sync_role_field_permissions(
            role,
            {str(m1.pk): [fields["name"].pk]},
            readonly_fields={
                str(m1.pk): [fields["name"].pk, fields["isbn"].pk],
                str(m2.pk): [fields["name"].pk],
            },
        )
        assert current_readonly_field_grants(role) == {str(m1.pk): {str(fields["name"].pk)}}

    def test_service_single_invalidation_and_no_rewrite(
        self, role, normal_user, menu_factory, field_tree, redis_commands
    ):
        _, fields = field_tree
        normal_user.roles.add(role)
        get_user_field_queryset(normal_user, "")
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        target_fields = {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]}
        redis_commands.clear()

        assert (
            sync_role_field_permissions(role, target_fields, readonly_fields={str(menu.pk): [fields["name"].pk]})
            is True
        )
        mutation = [name for name in redis_commands if name in ("SET", "INCR", "INCRBY", "DEL")]
        assert mutation.count("INCRBY") == 1, redis_commands
        assert all(name != "SCAN" for name in redis_commands)
        row = FieldPermission.objects.get(role=role, menu=menu)
        created = row.created_time

        redis_commands.clear()
        assert (
            sync_role_field_permissions(role, target_fields, readonly_fields={str(menu.pk): [fields["name"].pk]})
            is False
        )
        assert all(name not in ("INCRBY", "DEL") for name in redis_commands)

        redis_commands.clear()
        assert (
            sync_role_field_permissions(
                role,
                target_fields,
                readonly_fields={str(menu.pk): [fields["name"].pk, fields["isbn"].pk]},
            )
            is True
        )
        assert [name for name in redis_commands if name == "INCRBY"].count("INCRBY") == 1
        kept = FieldPermission.objects.get(role=role, menu=menu)
        assert kept.pk == row.pk and kept.created_time == created

    def test_role_save_with_readonly_only_does_not_rewrite_row(self, role, menu_factory, field_tree):
        _, fields = field_tree
        menu = menu_factory("menu", menu_type=Menu.MenuChoices.MENU)
        sync_role_field_permissions(
            role,
            {str(menu.pk): [fields["name"].pk, fields["isbn"].pk]},
            readonly_fields={str(menu.pk): [fields["name"].pk]},
        )
        row = FieldPermission.objects.get(role=role, menu=menu)
        created = row.created_time

        serializer = RoleSerializer(
            instance=role,
            data={"readonly_fields": {str(menu.pk): [fields["name"].pk]}},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

        kept = FieldPermission.objects.get(role=role, menu=menu)
        assert kept.pk == row.pk and kept.created_time == created
        assert current_readonly_field_grants(role) == {str(menu.pk): {str(fields["name"].pk)}}
