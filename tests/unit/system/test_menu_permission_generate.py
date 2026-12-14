# -*- coding: utf-8 -*-
"""菜单「自动添加API权限」批量生成/覆盖权限点：对外语义守护 + 批量查询回归。"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory

from system.models import Menu, MenuMeta, ModelLabelField
from system.services import permission_sync as sync
from system.views.admin.menu import MenuViewSet

pytestmark = pytest.mark.django_db

PERMISSIONS_URL = "/api/system/menu/{}/permissions"
# 任一已在 URL conf 注册的视图集：按其真实路由批量生成权限点
TARGET_VIEW = "system.views.admin.dict.DataDictViewSet"


def _make_parent(menu_factory):
    return menu_factory(name="perm-gen-parent", menu_type=Menu.MenuChoices.DIRECTORY)


@pytest.fixture
def perm_viewset(superuser):
    """脱离 HTTP 层直接驱动批量构建/落库的视图集实例（带请求用户以补齐审计字段）。"""
    viewset = MenuViewSet()
    request = APIRequestFactory().post("/api/system/menu/")
    request.user = superuser
    viewset.request = request
    return viewset


class TestMenuPermissionGenerateApi:
    """走完整接口链路：新建 / 预览 / 跳过既有 / 覆盖更新的对外语义。"""

    def test_generate_creates_permission_points(self, auth_client, menu_factory, superuser):
        parent = _make_parent(menu_factory)

        resp = auth_client.post(
            PERMISSIONS_URL.format(parent.pk), {"views": [TARGET_VIEW], "component": "PermGen"}, format="json"
        )

        assert resp.status_code == 200
        assert resp.json()["code"] == 1000
        created = Menu.objects.filter(parent=parent, menu_type=Menu.MenuChoices.PERMISSION)
        assert created.exists()
        assert created.filter(name="list:PermGen", method="GET").exists()
        for perm in created:
            assert perm.name.endswith(":PermGen")
            assert perm.is_active is True
            assert perm.meta.title.startswith("C-")
            # creator/modifier 与全局 pre_save 信号补齐的口径一致
            assert perm.creator == superuser
            assert perm.modifier == superuser

    def test_invalid_views_rejected(self, auth_client, menu_factory):
        parent = _make_parent(menu_factory)

        resp = auth_client.post(PERMISSIONS_URL.format(parent.pk), {"views": []}, format="json")

        assert resp.json()["code"] == 1001
        assert not Menu.objects.filter(parent=parent, menu_type=Menu.MenuChoices.PERMISSION).exists()

    def test_unknown_view_name_rejected(self, auth_client, menu_factory):
        """过期/拼错的视图名不得静默成功（0 条新增会误导管理员）。"""
        parent = _make_parent(menu_factory)

        resp = auth_client.post(
            PERMISSIONS_URL.format(parent.pk),
            {"views": ["system.views.admin.legacy.GoneViewSet"], "component": "PermGen"},
            format="json",
        )

        assert resp.json()["code"] == 1001
        assert not Menu.objects.filter(parent=parent, menu_type=Menu.MenuChoices.PERMISSION).exists()

    def test_generate_without_component_derives_clean_suffix(self, auth_client, menu_factory):
        """未传 component 时按视图类名推导后缀：权限码不带尾随空格（按钮授权按码精确匹配）。"""
        parent = _make_parent(menu_factory)

        resp = auth_client.post(PERMISSIONS_URL.format(parent.pk), {"views": [TARGET_VIEW]}, format="json")

        assert resp.json()["code"] == 1000
        names = list(
            Menu.objects.filter(parent=parent, menu_type=Menu.MenuChoices.PERMISSION).values_list("name", flat=True)
        )
        assert names
        assert all(name.endswith(":DataDict") for name in names)
        assert all(name == name.strip() for name in names)

    def test_dry_run_previews_without_persisting(self, auth_client, menu_factory):
        parent = _make_parent(menu_factory)

        resp = auth_client.post(
            PERMISSIONS_URL.format(parent.pk),
            {"views": [TARGET_VIEW], "component": "PermGen", "dry_run": True},
            format="json",
        )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["results"]
        assert data["create_count"] == len(data["results"])
        assert data["update_count"] == 0
        assert all(item["action"] == "create" for item in data["results"])
        assert all(item["title"].startswith("C-") for item in data["results"])
        assert not Menu.objects.filter(parent=parent, menu_type=Menu.MenuChoices.PERMISSION).exists()

    def test_skip_existing_keeps_existing_untouched(self, auth_client, menu_factory):
        parent = _make_parent(menu_factory)
        assert (
            auth_client.post(
                PERMISSIONS_URL.format(parent.pk), {"views": [TARGET_VIEW], "component": "PermGen"}, format="json"
            ).status_code
            == 200
        )
        before = {perm.name: (perm.path, perm.meta.title) for perm in Menu.objects.filter(parent=parent)}

        preview = auth_client.post(
            PERMISSIONS_URL.format(parent.pk),
            {"views": [TARGET_VIEW], "component": "PermGen", "skip_existing": True, "dry_run": True},
            format="json",
        )
        assert preview.json()["data"]["results"] == []

        resp = auth_client.post(
            PERMISSIONS_URL.format(parent.pk),
            {"views": [TARGET_VIEW], "component": "PermGen", "skip_existing": True},
            format="json",
        )
        assert resp.status_code == 200
        after = {perm.name: (perm.path, perm.meta.title) for perm in Menu.objects.filter(parent=parent)}
        assert after == before

    def test_regenerate_overwrites_with_update_semantics(self, auth_client, menu_factory, superuser):
        parent = _make_parent(menu_factory)
        assert (
            auth_client.post(
                PERMISSIONS_URL.format(parent.pk), {"views": [TARGET_VIEW], "component": "PermGen"}, format="json"
            ).status_code
            == 200
        )

        preview = auth_client.post(
            PERMISSIONS_URL.format(parent.pk),
            {"views": [TARGET_VIEW], "component": "PermGen", "dry_run": True},
            format="json",
        )
        data = preview.json()["data"]
        assert data["update_count"] == len(data["results"])
        assert data["create_count"] == 0
        assert all(item["action"] == "update" and item["title"].startswith("U-") for item in data["results"])

        resp = auth_client.post(
            PERMISSIONS_URL.format(parent.pk), {"views": [TARGET_VIEW], "component": "PermGen"}, format="json"
        )
        assert resp.status_code == 200
        perms = Menu.objects.filter(parent=parent, menu_type=Menu.MenuChoices.PERMISSION)
        assert perms.count() == len(data["results"])  # 覆盖更新不产生重复行
        assert all(perm.meta.title.startswith("U-") for perm in perms)
        assert all(perm.modifier == superuser for perm in perms)
        assert all(perm.creator == superuser for perm in perms)  # creator 不被覆盖更新改写


class TestRefreshTitlesFallback:
    def test_long_fallback_title_is_truncated(self, monkeypatch, menu_factory):
        """视图/action 无 docstring 时不得把完整模块路径写进标题（突破 24 字上限）。"""
        from types import SimpleNamespace

        from system.services.permission_sync import scan

        class _PlainViewSet:
            pass  # 无 docstring 的普通视图：get_view_permissions 不产出该路由

        monkeypatch.setattr(scan, "get_view_permissions", lambda view, suffix: [])
        monkeypatch.setattr(scan, "import_string", lambda path: _PlainViewSet)

        perm = menu_factory("list:Legacy", path="api/legacy$", method="GET")
        perm.meta.title = "占位" * 20
        perm.meta.save(update_fields=["title"])
        route = SimpleNamespace(
            url="api/legacy$",
            method="GET",
            view="system.views.admin.legacy.LegacyViewSet",
            actions={"get": "list"},
        )

        changed = scan.refresh_titles([route], perms=[perm])

        assert changed and changed[0][2] == "LegacyViewSet"
        assert len(changed[0][2]) <= 24


class TestCreatePermissionItems:
    def test_conflicting_name_does_not_leave_orphan_meta(self, menu_factory):
        """并发/同名冲突被 ignore_conflicts 跳过时，已插入的 meta 必须回收。"""
        from system.services.permission_sync.generate import _create_permission_items

        menu_factory("list:PermGen", path="api/demo$", method="GET")
        before = MenuMeta.objects.count()
        creates = [
            {
                "rank": 1,
                "is_active": True,
                "menu_type": Menu.MenuChoices.PERMISSION,
                "name": "list:PermGen",
                "parent": None,
                "path": "api/demo$",
                "method": "GET",
                "meta": {"title": "列表"},
                "model": [],
            },
            {
                "rank": 2,
                "is_active": True,
                "menu_type": Menu.MenuChoices.PERMISSION,
                "name": "create:PermGen",
                "parent": None,
                "path": "api/demo$",
                "method": "POST",
                "meta": {"title": "创建"},
                "model": [],
            },
        ]

        saved = _create_permission_items(creates, None)

        assert [menu.name for menu in saved] == ["create:PermGen"]
        assert MenuMeta.objects.count() == before + 1


class TestCrossTypeNameConflict:
    """同名菜单被页面/目录占用：预览必须报冲突，落库不得静默跳过。

    唯一约束是「未删除同名」（不是「同名权限点」）：只查 ``menu_type=PERMISSION`` 会让
    预览显示 create，执行时被 ``ignore_conflicts`` 静默跳过——管理员以为生成成功。
    """

    @staticmethod
    def _permission():
        return {
            "code": "list:PermGen",
            "url": "/api/system/demo/",
            "method": "GET",
            "description": "列表",
            "models": [],
        }

    def test_page_menu_with_same_name_is_previewed_as_conflict(self, perm_viewset, menu_factory):
        occupied = menu_factory("list:PermGen", menu_type=Menu.MenuChoices.MENU)

        items = perm_viewset._build_permission_items(None, [self._permission()], skip_existing=False)

        assert [action for action, _menu, _data in items] == ["conflict"]
        assert str(occupied.pk) in items[0][2]["reason"]
        payload = sync.serialize_permission_items(items)
        assert payload["create_count"] == 0
        assert payload["update_count"] == 0
        assert payload["conflict_count"] == 1
        assert payload["results"][0]["reason"]

    def test_save_rejects_conflicting_items(self, perm_viewset, menu_factory):
        menu_factory("list:PermGen", menu_type=Menu.MenuChoices.MENU)
        items = perm_viewset._build_permission_items(None, [self._permission()], skip_existing=False)

        with pytest.raises(ValidationError):
            perm_viewset._save_permission_items(items)

        assert not Menu.objects.filter(name="list:PermGen", menu_type=Menu.MenuChoices.PERMISSION).exists()
        assert Menu.objects.filter(name="list:PermGen", menu_type=Menu.MenuChoices.MENU).count() == 1


class TestMenuPermissionGenerateBatched:
    """批量构建/落库的查询面：存在集与角色模型各一次批量取回，不随权限点数量线性增长。"""

    @staticmethod
    def _permissions(count):
        return [
            {
                "code": f"list:Batch{i}",
                "url": f"/api/system/batch/{i}/",
                "method": "GET",
                "description": f"批量生成权限点 {i}",
                "models": ["system.demo"] if i % 2 else [],
            }
            for i in range(count)
        ]

    def test_build_queries_constant_per_call(self, perm_viewset, menu_factory):
        parent = _make_parent(menu_factory)
        ModelLabelField.objects.create(
            field_type=ModelLabelField.FieldChoices.ROLE, name="system.demo", label="示例模型"
        )

        with CaptureQueriesContext(connection) as ctx:
            items = perm_viewset._build_permission_items(parent, self._permissions(8), skip_existing=False)

        # 存在集 + 角色模型清单各一次批量查询（逐权限点回表时为 16 次）
        assert len(ctx.captured_queries) == 2
        assert [action for action, _menu, _data in items] == ["create"] * 8
        assert all(item[2]["meta"]["title"].startswith("C-") for item in items)
        assert [item[2]["rank"] for item in items] == list(range(10001, 10009))

    def test_build_reuses_existing_menu_with_update_semantics(self, perm_viewset, menu_factory):
        parent = _make_parent(menu_factory)
        existing = menu_factory(name="list:Batch0", method="GET")

        with CaptureQueriesContext(connection) as ctx:
            items = perm_viewset._build_permission_items(parent, self._permissions(2), skip_existing=False)

        assert len(ctx.captured_queries) == 2
        by_name = {data["name"]: (action, menu) for action, menu, data in items}
        assert by_name["list:Batch0"][0] == "update"
        assert by_name["list:Batch0"][1].pk == existing.pk
        assert by_name["list:Batch1"][0] == "create"
        titles = {data["name"]: data["meta"]["title"] for _action, _menu, data in items}
        assert titles["list:Batch0"].startswith("U-")
        assert titles["list:Batch1"].startswith("C-")

    def test_build_skips_existing_when_asked(self, perm_viewset, menu_factory):
        parent = _make_parent(menu_factory)
        menu_factory(name="list:Batch0", method="GET")

        items = perm_viewset._build_permission_items(parent, self._permissions(2), skip_existing=True)

        assert [data["name"] for _action, _menu, data in items] == ["list:Batch1"]

    def test_save_syncs_role_model_links(self, perm_viewset, menu_factory, superuser):
        parent = _make_parent(menu_factory)
        ModelLabelField.objects.create(
            field_type=ModelLabelField.FieldChoices.ROLE, name="system.demo", label="示例模型"
        )
        ModelLabelField.objects.create(
            field_type=ModelLabelField.FieldChoices.ROLE, name="system.gone", label="移除模型"
        )

        def _build(models):
            return perm_viewset._build_permission_items(
                parent,
                [
                    {
                        "code": "list:Sync",
                        "url": "/api/system/sync/",
                        "method": "GET",
                        "description": "同步",
                        "models": models,
                    }
                ],
                skip_existing=False,
            )

        saved = perm_viewset._save_permission_items(_build(["system.demo", "system.gone"]))
        assert len(saved) == 1
        assert set(saved[0].model.values_list("name", flat=True)) == {"system.demo", "system.gone"}
        assert saved[0].creator == superuser
        assert saved[0].meta.title.startswith("C-")

        # 覆盖更新：角色模型关联按差集收敛到目标清单
        saved = perm_viewset._save_permission_items(_build(["system.demo"]))
        assert set(saved[0].model.values_list("name", flat=True)) == {"system.demo"}
        assert saved[0].meta.title.startswith("U-")
        assert saved[0].modifier == superuser

        # 目标清单清空：关联整体移除
        saved = perm_viewset._save_permission_items(_build([]))
        assert list(saved[0].model.all()) == []

    def test_save_query_count_bounded(self, perm_viewset, menu_factory):
        parent = _make_parent(menu_factory)
        items = perm_viewset._build_permission_items(parent, self._permissions(10), skip_existing=False)

        with CaptureQueriesContext(connection) as ctx:
            saved = perm_viewset._save_permission_items(items)

        assert len(saved) == 10
        # 批量写入仅需个位数语句；逐条校验+保存时为每权限点多条（约 5×10）
        assert len(ctx.captured_queries) <= 12
