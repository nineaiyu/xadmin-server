# -*- coding: utf-8 -*-
"""数据权限列表的菜单元数据读取次数。

``menu`` 关联字段输出 ``meta__title``，视图声明了
``prefetch_related_fields = ("menu__meta", "userrole_set")``。
框架的自动推断曾把同一条 ``menu`` 关系再包一层 ``to_attr`` 预取：两批 Menu 实例互不共享
缓存，嵌套预取填好的 meta 落在默认预取那批上，而序列化读的是 ``to_attr`` 那批，于是
「每行 × 每个菜单」各查一次菜单元数据（10 行 × 2 菜单 = 21 条 menumeta 查询），并多出
一条重复的关联查询。本模块锁定「菜单元数据只查一次」与响应字段形状不变。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from system.models import DataPermission

pytestmark = pytest.mark.django_db

LIST_URL = "/api/system/permission"
ROWS = 10
MENUS_PER_ROW = 2

MENU_META_SQL = 'FROM "system_menumeta"'
# 关联表在 SQL 里可能出现在 FROM / JOIN 段（列表注解与分页计数都会命中）；
# 菜单预取与角色预取（反向 M2M）都使用 _prefetch_related_val_datapermission_id 别名，
# 列表注解/分页计数也 JOIN 菜单关联表，因此只按「从菜单表取行」判定菜单元数据预取
PERMISSION_MENU_SQL = 'FROM "system_menu"'


def _rule():
    return {"table": "*", "field": "creator", "type": "value.user.id", "value": "", "match": "exact"}


def _seed(menu_factory, rows=ROWS, menus_per_row=MENUS_PER_ROW):
    """N 条数据权限，每条绑定 M 个权限点菜单（meta 各一行）。"""
    created = []
    for index in range(rows):
        menus = [
            menu_factory(
                f"{method}:QueryProbe{index}",
                path=f"api/query-probe/{index}$",
                method=method,
            )
            for method in ("GET", "POST", "DELETE", "PATCH")[:menus_per_row]
        ]
        permission = DataPermission.objects.create(name=f"查询计数规则{index}", rules=[_rule()])
        permission.menu.add(*menus)
        created.append(permission)
    return created


def _count(ctx, needle):
    return len([query for query in ctx.captured_queries if needle in query["sql"]])


class TestPermissionListQueries:
    def test_menu_meta_read_once_for_full_page(self, auth_client, menu_factory):
        """整页（10 行 × 2 菜单）只查一次菜单元数据与一次关联表。"""
        _seed(menu_factory)
        assert auth_client.get(LIST_URL, {"page": 1, "size": ROWS}).status_code == 200

        with CaptureQueriesContext(connection) as ctx:
            response = auth_client.get(LIST_URL, {"page": 1, "size": ROWS})

        assert response.status_code == 200, response.data
        rows = response.data["data"]["results"]
        assert len(rows) == ROWS, "列表应有整页行（否则查询计数会平凡通过）"
        assert _count(ctx, MENU_META_SQL) == 1, [
            query["sql"][:160] for query in ctx.captured_queries if MENU_META_SQL in query["sql"]
        ]
        assert _count(ctx, PERMISSION_MENU_SQL) == 1, [
            query["sql"][:160] for query in ctx.captured_queries if PERMISSION_MENU_SQL in query["sql"]
        ]

    def test_row_shape_unchanged(self, auth_client, menu_factory):
        """响应字段与生效范围口径不变：菜单项仍是 pk/name/parent_id/meta__title(+label)。"""
        permission = _seed(menu_factory, rows=1, menus_per_row=1)[0]

        response = auth_client.get(LIST_URL, {"page": 1, "size": 1})

        assert response.status_code == 200, response.data
        row = response.data["data"]["results"][0]
        for key in (
            "pk",
            "name",
            "is_active",
            "mode_type",
            "menu",
            "description",
            "rules",
            "rule_count",
            "menu_count",
            "user_count",
            "dept_count",
            "roles",
            "created_time",
        ):
            assert key in row, key
        assert row["pk"] == str(permission.pk)
        assert row["menu_count"] == 1
        bound = row["menu"][0]
        assert set(bound) == {"pk", "name", "parent_id", "meta__title", "label"}
        assert bound["meta__title"] == "GET:QueryProbe0"
        assert str(bound["pk"]) == str(permission.menu.first().pk)


class TestDataPermissionOrdering:
    """列表分页稳定性：聚合注解会清掉模型 ``Meta.ordering``，必须显式补回。"""

    def test_annotated_list_queryset_is_ordered(self):
        from system.views.admin.permission import DataPermissionViewSet

        view = DataPermissionViewSet()
        view.action = "list"
        queryset = view.get_queryset()

        assert queryset.ordered is True, "聚合注解后 queryset 丢排序：分页器会告警且跨页不稳定"
        assert tuple(queryset.query.order_by) == ("-created_time", "-pk")

    def test_paged_list_has_no_gap_or_duplicate(self, auth_client):
        """3 行按每页 2 行取两页：跨页无重复、无遗漏，且不再抛 UnorderedObjectListWarning。"""
        import warnings

        from django.core.paginator import UnorderedObjectListWarning

        for index in range(3):
            DataPermission.objects.create(name=f"分页规则{index}", rules=[_rule()])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            first = auth_client.get(LIST_URL, {"page": 1, "size": 2})
            second = auth_client.get(LIST_URL, {"page": 2, "size": 2})

        assert first.status_code == 200, first.data
        assert second.status_code == 200, second.data
        assert not [item for item in caught if issubclass(item.category, UnorderedObjectListWarning)], (
            "列表分页仍在告警无序"
        )

        pks = [row["pk"] for response in (first, second) for row in response.data["data"]["results"]]
        assert len(pks) == 3
        assert len(set(pks)) == 3, f"跨页出现重复行：{pks}"
