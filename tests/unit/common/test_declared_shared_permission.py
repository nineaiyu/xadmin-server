# -*- coding: utf-8 -*-
"""声明式权限码（元组）与共享多码端点（priority / field_groups）的协同回归。

同一 ``path+method`` 登记多个权限码时，URL 轨道通过 ``permission_meta`` 注册表
选择主权限点并按端点（path）聚合字段权限并集；声明轨道按 ``permission_map``
元组顺序选码。两者在「元组顺序与注册表 priority 一致」时必须得到同一个
``request.user.menu`` 与同一字段面，且共享端点的写入字段隔离不因声明而绕过。
"""

import pytest
from django.core.cache import cache as django_cache

from common.core import permission_meta
from common.core.permission import get_user_permission
from settings.views.basic import BasicSettingViewSet
from system.models import FieldPermission, ModelLabelField
from system.models.tag import Tag
from system.views.platform.tag import TagViewSet

pytestmark = pytest.mark.django_db

TAGS_URL = "/api/system/tags"
BASIC_URL = "/api/settings/basic"


@pytest.fixture
def shared_registry_cleanup():
    """注册表是导入期状态：只移除/恢复本用例新增的声明。"""
    before = dict(permission_meta.SHARED_PERMISSION_REGISTRY)
    yield
    permission_meta.SHARED_PERMISSION_REGISTRY.clear()
    permission_meta.SHARED_PERMISSION_REGISTRY.update(before)


def _tag_field_permission(role, menu, *field_names):
    root = ModelLabelField.objects.create(name="system.tag", label="标签", field_type=ModelLabelField.FieldChoices.ROLE)
    children = [
        ModelLabelField.objects.create(name=name, label=name, parent=root, field_type=ModelLabelField.FieldChoices.ROLE)
        for name in field_names
    ]
    FieldPermission.objects.create(role=role, menu=menu).field.add(*children)


def test_declared_tuple_matches_url_track_primary_and_field_scope(
    api_client, normal_user, role, menu_factory, monkeypatch, shared_registry_cleanup
):
    permission_meta.register_shared_permission(
        permission_meta.SharedPermissionSpec(path="api/system/tags", method="GET", priority=("first:Tag", "second:Tag"))
    )
    first = menu_factory("first:Tag", path="api/system/tags$", method="GET")
    second = menu_factory("second:Tag", path="api/system/tags$", method="GET")
    role.menu.add(first, second)
    _tag_field_permission(role, first, "pk")
    _tag_field_permission(role, second, "name")
    Tag.objects.create(name="一致性标签")
    django_cache.clear()
    api_client.force_authenticate(user=normal_user)

    # URL 轨道：按注册表 priority 选主权限点，字段面取同 path 多码并集
    monkeypatch.setattr(TagViewSet, "permission_map", {})
    url_resp = api_client.get(TAGS_URL)
    assert url_resp.status_code == 200
    url_menu = normal_user.menu
    url_row = next(item for item in url_resp.data["data"]["results"] if item["name"] == "一致性标签")
    assert url_menu == first.pk
    assert set(url_row.keys()) == {"pk", "name"}

    # 声明轨道：元组按 priority 顺序声明，主权限点与字段面必须与 URL 轨道一致
    monkeypatch.setattr(TagViewSet, "permission_map", {"list": ("first:Tag", "second:Tag")})
    declared_resp = api_client.get(TAGS_URL)
    assert declared_resp.status_code == 200
    declared_row = next(item for item in declared_resp.data["data"]["results"] if item["name"] == "一致性标签")
    assert normal_user.menu == url_menu
    assert set(declared_row.keys()) == set(url_row.keys())


def test_declared_tuple_keeps_shared_priority_and_field_groups(
    api_client, normal_user, role, menu_factory, monkeypatch
):
    basic_menu = menu_factory("partialUpdate:SettingBasic", path="api/settings/basic$", method="PATCH")
    watermark_menu = menu_factory("partialUpdate:SettingWatermark", path="api/settings/basic$", method="PATCH")
    role.menu.add(basic_menu, watermark_menu)
    django_cache.clear()
    expected_primary = get_user_permission(normal_user, "PATCH")["api/settings/basic$"][0]
    assert expected_primary == basic_menu.pk

    monkeypatch.setattr(
        BasicSettingViewSet,
        "permission_map",
        {"partial_update": ("partialUpdate:SettingBasic", "partialUpdate:SettingWatermark")},
    )
    api_client.force_authenticate(user=normal_user)
    resp = api_client.patch(BASIC_URL, {"SITE_URL": "https://xadmin.example.com"}, format="json")
    assert resp.status_code == 200, resp.data
    assert normal_user.menu == expected_primary


def test_declared_tuple_keeps_shared_field_group_isolation(api_client, normal_user, role, menu_factory, monkeypatch):
    watermark_menu = menu_factory("partialUpdate:SettingWatermark", path="api/settings/basic$", method="PATCH")
    role.menu.add(watermark_menu)
    django_cache.clear()
    monkeypatch.setattr(
        BasicSettingViewSet,
        "permission_map",
        {"partial_update": ("partialUpdate:SettingBasic", "partialUpdate:SettingWatermark")},
    )
    api_client.force_authenticate(user=normal_user)

    denied = api_client.patch(BASIC_URL, {"SITE_URL": "https://evil.example.com"}, format="json")
    assert denied.status_code == 400
    assert "SITE_URL" in str(denied.data)

    allowed = api_client.patch(BASIC_URL, {"FRONT_END_WEB_WATERMARK_TEXT": "内部资料"}, format="json")
    assert allowed.status_code == 200, allowed.data
    assert normal_user.menu == watermark_menu.pk
