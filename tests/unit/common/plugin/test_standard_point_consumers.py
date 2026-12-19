# -*- coding: utf-8 -*-
"""标准扩展点真实消费点守护：core.search.provider / core.menu.provider / core.approval.biz_renderer。

覆盖每个已接线点的三种口径：
1. 注册贡献后消费点生效（搜索分组合并 / 动态菜单节点并入路由树 / 审批业务摘要渲染）；
2. 贡献抛异常时内置行为不回归（异常隔离）；
3. 无贡献或卸载贡献后行为与内置一致（动态项消失）。
"""

import json
from types import SimpleNamespace

import pytest

from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.standard_points import (
    APPROVAL_BIZ_RENDERER_POINT,
    MENU_PROVIDER_POINT,
    SEARCH_PROVIDER_POINT,
)
from system.models import Menu, MenuMeta, Tag
from system.search import run_global_search

pytestmark = pytest.mark.django_db

ROUTES_URL = "/api/system/routes"


@pytest.fixture(autouse=True)
def _reset_extensions():
    reset_extension_points()
    yield
    reset_extension_points()


def _search_group(query, context=None):
    return [
        {
            "key": "widget",
            "label": "Widgets",
            "route": "/widget/index",
            "search_field": "name",
            "items": [{"pk": "w-1", "text": f"hit:{query}", "meta": {"owner": "alice"}}],
        }
    ]


def _dynamic_node(user, context=None):
    return [
        {
            "name": "plugin-page",
            "path": "/plugin/page",
            "component": "/plugin/page/index",
            "meta": {"title": "插件页面", "icon": "Menu"},
        }
    ]


def _seed_menu():
    meta = MenuMeta.objects.create(title="种子菜单")
    Menu.objects.create(
        name="seed-menu",
        path="/seed/index",
        component="/seed/index",
        menu_type=Menu.MenuChoices.MENU,
        meta=meta,
    )


def _route_payload(response):
    return json.loads(response.content.decode())


def _route_child_names(body):
    return [child["name"] for node in body["data"] for child in (node.get("children") or [])]


class TestSearchProviderConsumer:
    def test_registered_provider_group_is_merged(self, superuser):
        get_extension_hub().register(SEARCH_PROVIDER_POINT, "unit.widget", _search_group)
        groups = run_global_search(superuser, "alpha")
        widget = next((group for group in groups if group["key"] == "widget"), None)
        assert widget is not None
        assert widget["label"] == "Widgets"
        assert widget["route"] == "/widget/index"
        assert widget["search_field"] == "name"
        assert widget["total"] == 1
        assert widget["items"] == [{"pk": "w-1", "text": "hit:alpha", "meta": {"owner": "alice"}}]

    def test_scope_filters_provider_group(self, superuser):
        get_extension_hub().register(SEARCH_PROVIDER_POINT, "unit.widget", _search_group)
        assert run_global_search(superuser, "alpha", scope="user") == []
        assert [group["key"] for group in run_global_search(superuser, "alpha", scope="widget")] == ["widget"]

    def test_provider_exception_does_not_break_builtin_search(self, superuser):
        Tag.objects.create(name="扩展异常标签")

        def broken(query, context=None):
            raise RuntimeError("provider boom")

        get_extension_hub().register(SEARCH_PROVIDER_POINT, "unit.broken", broken)
        groups = run_global_search(superuser, "扩展异常标签")
        assert any(group["key"] == "tag" for group in groups)

    def test_invalid_group_structure_is_skipped(self, superuser):
        get_extension_hub().register(SEARCH_PROVIDER_POINT, "unit.invalid", lambda query, context=None: [{"key": ""}])
        assert run_global_search(superuser, "alpha") == []

    def test_no_contribution_keeps_builtin_behavior(self, superuser):
        Tag.objects.create(name="无扩展标签")
        groups = run_global_search(superuser, "无扩展标签")
        assert [group["key"] for group in groups] == ["tag"]
        assert run_global_search(superuser, "无匹配词") == []


class TestMenuProviderConsumer:
    def test_registered_provider_node_is_merged(self, auth_client, superuser):
        _seed_menu()
        get_extension_hub().register(MENU_PROVIDER_POINT, "unit.plugin_menu", _dynamic_node)
        body = _route_payload(auth_client.get(ROUTES_URL))
        names = _route_child_names(body)
        assert "plugin-page" in names
        assert "seed-menu" in names

    def test_provider_exception_does_not_break_seed_menu(self, auth_client, superuser):
        _seed_menu()

        def broken(user, context=None):
            raise RuntimeError("menu provider boom")

        get_extension_hub().register(MENU_PROVIDER_POINT, "unit.broken_menu", broken)
        response = auth_client.get(ROUTES_URL)
        assert response.status_code == 200
        assert "seed-menu" in _route_child_names(_route_payload(response))

    def test_unregistered_provider_node_disappears(self, auth_client, superuser):
        get_extension_hub().register(MENU_PROVIDER_POINT, "unit.plugin_menu", _dynamic_node)
        first = _route_payload(auth_client.get(ROUTES_URL))
        assert "plugin-page" in _route_child_names(first)
        get_extension_hub().unregister(MENU_PROVIDER_POINT, "unit.plugin_menu")
        # 缓存键含菜单扩展点修订号：卸载贡献即换键刷新，无需等待 24h 或手工清缓存
        second = _route_payload(auth_client.get(ROUTES_URL))
        assert "plugin-page" not in _route_child_names(second)

    def test_registered_provider_refreshes_cached_response(self, auth_client, superuser):
        """先缓存无动态菜单的响应，再注册菜单贡献：缓存键随修订号变化，立即返回新菜单。"""
        _seed_menu()
        before = _route_payload(auth_client.get(ROUTES_URL))
        assert "plugin-page" not in _route_child_names(before)

        get_extension_hub().register(MENU_PROVIDER_POINT, "unit.plugin_menu", _dynamic_node)
        after = _route_payload(auth_client.get(ROUTES_URL))
        names = _route_child_names(after)
        assert "plugin-page" in names
        assert "seed-menu" in names

    def test_invalid_node_structure_is_skipped(self, auth_client, superuser):
        get_extension_hub().register(
            MENU_PROVIDER_POINT, "unit.invalid_menu", lambda user, context=None: [{"path": ""}]
        )
        response = auth_client.get(ROUTES_URL)
        assert response.status_code == 200
        assert _route_payload(response)["data"] == []

    def test_no_contribution_keeps_seed_menu_behavior(self, auth_client, superuser):
        _seed_menu()
        body = _route_payload(auth_client.get(ROUTES_URL))
        assert _route_child_names(body) == ["seed-menu"]

    def test_illegal_nodes_and_unknown_fields_are_filtered(self, auth_client, superuser):
        deep_node = {"name": "deep-leaf", "path": "/deep/leaf", "meta": {}}
        for index in range(9):
            deep_node = {
                "name": f"deep-{index}",
                "path": f"/deep/{index}",
                "meta": {},
                "children": [deep_node],
            }

        def provider(user, context=None):
            return [
                {"name": "bad-path", "path": "//evil", "meta": {}},
                {"name": "traversal", "path": "/acme/../secret", "meta": {}},
                {"name": "bad-component", "path": "/bad/component", "component": "../escape", "meta": {}},
                {
                    "name": "bad-child-parent",
                    "path": "/bad/child-parent",
                    "meta": {},
                    "children": [{"name": "bad-child", "path": "/bad/child", "component": "bad component", "meta": {}}],
                },
                deep_node,
                {"name": "valid", "path": "/valid/page", "component": "/valid/page/index", "meta": {"title": "Valid"}},
                {"name": "valid-extra", "path": "/valid/extra", "meta": {"title": "Extra"}, "evil": "leak"},
            ]

        get_extension_hub().register(MENU_PROVIDER_POINT, "unit.filter_menu", provider)
        body = _route_payload(auth_client.get(ROUTES_URL))
        names = _route_child_names(body)
        assert "valid" in names
        assert "valid-extra" in names
        for rejected in ("bad-path", "traversal", "bad-component", "bad-child-parent", "deep-8"):
            assert rejected not in names
        assert "leak" not in json.dumps(body, ensure_ascii=False)


class TestRoutesCacheKeyRevision:
    """路由缓存键随菜单扩展点修订号变化（贡献注册 / 卸载即换键）。"""

    @staticmethod
    def _cache_key():
        from system.views.user.routes import UserRoutesAPIView

        def view_method():
            return None

        request = SimpleNamespace(user=SimpleNamespace(pk=1))
        view = UserRoutesAPIView()
        return view.get_cache_key(view_instance=view, view_method=view_method, request=request, args=(), kwargs={})

    def test_cache_key_stable_without_contribution_changes(self):
        assert self._cache_key() == self._cache_key()

    def test_cache_key_changes_after_register_and_unregister(self):
        base = self._cache_key()
        get_extension_hub().register(MENU_PROVIDER_POINT, "unit.key_menu", _dynamic_node)
        registered = self._cache_key()
        assert registered != base
        get_extension_hub().unregister(MENU_PROVIDER_POINT, "unit.key_menu")
        assert self._cache_key() != registered


class TestApprovalBizRendererConsumer:
    class _Instance:
        biz_type = "unit_ext_biz"
        biz_id = "42"

    @staticmethod
    def _summary():
        return {
            "type": "unit_ext_biz",
            "label": "扩展业务",
            "title": "ext",
            "status": "ok",
            "fields": [],
            "missing": False,
        }

    def test_registered_provider_renders_summary(self):
        from approval.services.approval_flow.biz import biz_summary

        get_extension_hub().register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.biz_ext",
            lambda instance, context=None: self._summary(),
            metadata={"biz_type": "unit_ext_biz"},
        )
        assert biz_summary(self._Instance()) == self._summary()

    def test_provider_only_matches_metadata_biz_type(self):
        from approval.services.approval_flow.biz import biz_summary

        hub = get_extension_hub()
        hub.register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.other_biz",
            lambda instance, context=None: {**self._summary(), "type": "other_biz"},
            metadata={"biz_type": "other_biz"},
        )
        hub.register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.no_meta",
            lambda instance, context=None: self._summary(),
        )
        summary = biz_summary(self._Instance())
        assert summary["type"] == "unit_ext_biz"
        assert summary["missing"] is True

    def test_provider_exception_degrades_and_falls_back_to_next(self):
        from approval.services.approval_flow.biz import biz_summary

        def broken(instance, context=None):
            raise RuntimeError("biz renderer boom")

        hub = get_extension_hub()
        hub.register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.broken_biz",
            broken,
            priority=10,
            metadata={"biz_type": "unit_ext_biz"},
        )
        hub.register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.fallback_biz",
            lambda instance, context=None: self._summary(),
            metadata={"biz_type": "unit_ext_biz"},
        )
        assert biz_summary(self._Instance()) == self._summary()

        hub.unregister(APPROVAL_BIZ_RENDERER_POINT, "unit.fallback_biz")
        assert biz_summary(self._Instance())["missing"] is True

    def test_unregistered_provider_restores_missing(self):
        from approval.services.approval_flow.biz import biz_summary

        hub = get_extension_hub()
        hub.register(
            APPROVAL_BIZ_RENDERER_POINT,
            "unit.biz_ext",
            lambda instance, context=None: self._summary(),
            metadata={"biz_type": "unit_ext_biz"},
        )
        assert biz_summary(self._Instance())["missing"] is False
        hub.unregister(APPROVAL_BIZ_RENDERER_POINT, "unit.biz_ext")
        summary = biz_summary(self._Instance())
        assert summary["missing"] is True
        assert summary["type"] == "unit_ext_biz"

    def test_no_contribution_keeps_missing_behavior(self):
        from approval.services.approval_flow.biz import biz_summary

        summary = biz_summary(self._Instance())
        assert summary == {
            "type": "unit_ext_biz",
            "label": "unit_ext_biz",
            "title": "",
            "status": "",
            "fields": [],
            "missing": True,
        }
