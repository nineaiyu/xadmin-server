# -*- coding: utf-8 -*-
"""声明式权限码 ``permission_map``（双轨权限解析）的单元测试。

覆盖：声明视图按权限码定位权限点（与数据库 URL 无关）、声明权威性（不回退 URL）、
声明码缺失 fail-closed、未声明视图 / action 保持 URL 匹配、元组优先级与 HEAD 归一，
以及 ``TagViewSet`` 真实声明端到端。
"""

import logging

import pytest
from django.core.cache import cache as django_cache

from system.models import FieldPermission, ModelLabelField
from system.models.tag import Tag
from system.views.platform.tag import TagViewSet

pytestmark = pytest.mark.django_db

TAGS_URL = "/api/system/tags"
BOOK_LIST_URL = "/api/demo/book"


def _grant(role, *menus):
    role.menu.add(*menus)
    django_cache.clear()


def _tag_field_permission(role, menu, *field_names):
    root = ModelLabelField.objects.create(name="system.tag", label="标签", field_type=ModelLabelField.FieldChoices.ROLE)
    children = [
        ModelLabelField.objects.create(name=name, label=name, parent=root, field_type=ModelLabelField.FieldChoices.ROLE)
        for name in field_names
    ]
    FieldPermission.objects.create(role=role, menu=menu).field.add(*children)


class TestDeclaredPermissionResolution:
    def test_declared_code_resolves_ignoring_menu_path_and_uses_its_field_scope(
        self, api_client, normal_user, role, menu_factory
    ):
        """持有声明码但菜单 path 与请求 URL 完全不同：仍通过，字段权限按该权限点生效。"""
        menu = menu_factory("list:Tag", path="api/other/url$", method="GET")
        _grant(role, menu)
        _tag_field_permission(role, menu, "pk", "name")
        Tag.objects.create(name="范围外标签")

        api_client.force_authenticate(user=normal_user)
        resp = api_client.get(TAGS_URL)

        assert resp.status_code == 200
        results = resp.data["data"]["results"]
        row = next(item for item in results if item["name"] == "范围外标签")
        # 字段权限按命中的权限点收窄（只暴露白名单 pk/name），而非退回全字段
        assert set(row.keys()) == {"pk", "name"}
        assert normal_user.menu == menu.pk

    def test_declared_code_denies_without_falling_back_to_url_match(self, api_client, normal_user, role, menu_factory):
        """不持有声明码时 403：即使 URL 匹配能命中别的权限点也不回退放行（声明权威）。"""
        other = menu_factory("list:Other", path="api/system/tags$", method="GET")
        _grant(role, other)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(TAGS_URL)

        assert resp.status_code == 403

    def test_missing_declared_code_denied_with_warning(
        self, api_client, normal_user, role, menu_factory, monkeypatch, caplog
    ):
        """声明码在数据库不存在（种子/配置缺失）→ fail-closed 403 并告警。"""
        menu = menu_factory("list:Tag", path="api/system/tags$", method="GET")
        _grant(role, menu)
        monkeypatch.setattr(TagViewSet, "permission_map", {"list": "missing:Tag"})
        api_client.force_authenticate(user=normal_user)

        with caplog.at_level(logging.WARNING, logger="xadmin.common.core.permission"):
            resp = api_client.get(TAGS_URL)

        assert resp.status_code == 403
        assert any("missing in database" in record.getMessage() for record in caplog.records)

    def test_tuple_picks_first_held_code_in_declaration_order(
        self, api_client, normal_user, role, menu_factory, monkeypatch
    ):
        """元组声明按声明顺序取第一个用户持有的码。"""
        first = menu_factory("first:Tag", path="api/other/first$", method="GET")
        second = menu_factory("second:Tag", path="api/other/second$", method="GET")
        _grant(role, first, second)
        monkeypatch.setattr(TagViewSet, "permission_map", {"list": ("first:Tag", "second:Tag")})
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(TAGS_URL)

        assert resp.status_code == 200
        assert normal_user.menu == first.pk

    def test_tuple_falls_through_to_second_when_first_not_held(
        self, api_client, normal_user, role, menu_factory, monkeypatch
    ):
        """用户只持有第二个码时选第二个。"""
        menu_factory("first:Tag", path="api/other/first$", method="GET")
        second = menu_factory("second:Tag", path="api/other/second$", method="GET")
        _grant(role, second)
        monkeypatch.setattr(TagViewSet, "permission_map", {"list": ("first:Tag", "second:Tag")})
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(TAGS_URL)

        assert resp.status_code == 200
        assert normal_user.menu == second.pk

    def test_head_request_uses_same_declaration_as_get(self, api_client, normal_user, role, menu_factory):
        """HEAD 与 GET 同口径（方法归一），不因请求方法不同误拒声明码。"""
        menu = menu_factory("list:Tag", path="api/other/url$", method="GET")
        _grant(role, menu)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.head(TAGS_URL)

        assert resp.status_code == 200
        assert normal_user.menu == menu.pk


class TestUndeclaredTracksUrlMatch:
    def test_undeclared_view_keeps_url_matching(self, api_client, normal_user, role, menu_factory):
        """未声明 permission_map 的视图保持原 URL 权限点匹配行为。"""
        menu = menu_factory("p-list", path="api/demo/book$", method="GET")
        _grant(role, menu)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(BOOK_LIST_URL)

        assert resp.status_code == 200
        assert resp.data["data"]["total"] == 0

    def test_undeclared_action_on_declared_view_falls_back_to_url(self, api_client, normal_user, role, menu_factory):
        """已声明视图里未写入 map 的 action（update/PUT）走 URL 匹配轨道。"""
        tag = Tag.objects.create(name="待改标签")
        menu = menu_factory("update:Tag", path="api/system/tags/(?P<pk>[^/.]+)$", method="PUT")
        _grant(role, menu)
        _tag_field_permission(role, menu, "pk", "name")
        api_client.force_authenticate(user=normal_user)

        resp = api_client.put(f"{TAGS_URL}/{tag.pk}", {"name": "改后标签"}, format="json")

        assert resp.status_code == 200
        assert resp.data["data"]["name"] == "改后标签"


class TestTagViewSetDeclaration:
    def test_list_allowed_with_list_tag_permission(self, api_client, normal_user, role, menu_factory):
        """真实声明端到端：持有 list:Tag 的普通人访问标签列表 200 且 menu 正确。"""
        menu = menu_factory("list:Tag", path="api/system/tags$", method="GET")
        _grant(role, menu)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(TAGS_URL)

        assert resp.status_code == 200
        assert normal_user.menu == menu.pk

    def test_list_denied_without_list_tag_permission(self, api_client, normal_user, role, menu_factory):
        """无 list:Tag 权限点（即使 URL 命中别的权限点）→ 403。"""
        other = menu_factory("list:Other", path="api/system/tags$", method="GET")
        _grant(role, other)
        api_client.force_authenticate(user=normal_user)

        resp = api_client.get(TAGS_URL)

        assert resp.status_code == 403
