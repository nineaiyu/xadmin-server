# -*- coding: utf-8 -*-
"""整帧聚合的帧级 memo：同帧多卡不重复解析白名单 / 字段权限。

大屏与仪表盘的 WS 推送没有 HTTP 请求对象，请求级 memo 天然失效——改造前每张卡都
各自重查模型白名单与字段权限，查询量随卡片数线性放大。本模块守护
``dataset.utils.memo.frame_memo_scope`` 的去重效果、作用域边界与帧结果不变。
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from dataset.dashboard_data import build_dashboard_data_payload, collect_dashboard_cards
from dataset.models.dataset import Dashboard, Dataset
from dataset.models.screen import Screen
from dataset.screen_data import build_screen_data_payload, execute_card, load_datasets
from dataset.utils.dataset import available_fields, viewer_visible_fields
from dataset.utils.memo import _FRAME_MEMO, frame_memo_scope
from system.models import ModelLabelField

pytestmark = pytest.mark.django_db

MODEL = "identity.userinfo"
WHITELIST_TABLE = "system_modellabelfield"
FIELD_PERMISSION_TABLE = "system_fieldpermission"


@pytest.fixture
def model_registry():
    """字段注册表：identity.userinfo 白名单节点（与数据集用例同款）。"""
    root, _ = ModelLabelField.objects.get_or_create(
        name=MODEL,
        defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": "用户"},
    )
    for name in ("username", "nickname"):
        ModelLabelField.objects.get_or_create(
            name=name,
            parent=root,
            defaults={"field_type": ModelLabelField.FieldChoices.DATA, "label": name},
        )
    return root


@pytest.fixture
def dataset(model_registry, superuser):
    return Dataset.objects.create(
        name="帧级 memo 数据集",
        bound_model=MODEL,
        columns=["username"],
        filters=[],
        row_limit=100,
        visibility="shared",
        creator=superuser,
    )


def _make_dashboard(creator, dataset, cards):
    """N 张数字卡：每卡取数参数不同（绕过同帧结果缓存），隔离逐卡固定开销。"""
    layout = [
        {
            "id": f"card-{index}",
            "dataset": str(dataset.pk),
            "title": f"卡片-{index}",
            "chart_type": "number",
            "metric": "count",
            "value_field": f"username-{index}",
        }
        for index in range(cards)
    ]
    return Dashboard.objects.create(
        name=f"帧级 memo 看板-{cards} 卡", layout=layout, visibility="shared", creator=creator
    )


def _count_queries(table, func):
    """func 执行期间命中 table 的 SQL 条数。"""
    with CaptureQueriesContext(connection) as captured:
        func()
    return sum(1 for item in captured.captured_queries if f'"{table}"' in item["sql"])


class TestFrameMemoScope:
    def test_scope_resolves_whitelist_once(self, model_registry):
        def repeated():
            for _ in range(3):
                available_fields(MODEL)

        # 无作用域：保持改造前行为（逐次重查，不做任何跨调用缓存）
        assert _count_queries(WHITELIST_TABLE, repeated) == 3

        def scoped():
            with frame_memo_scope():
                repeated()

        assert _count_queries(WHITELIST_TABLE, scoped) == 1

    def test_scope_resolves_field_permission_once(self, model_registry, normal_user):
        def repeated():
            for _ in range(2):
                viewer_visible_fields(MODEL, normal_user)

        assert _count_queries(FIELD_PERMISSION_TABLE, repeated) == 2

        def scoped():
            with frame_memo_scope():
                repeated()

        assert _count_queries(FIELD_PERMISSION_TABLE, scoped) == 1

    def test_scope_container_released_after_exit(self, model_registry):
        assert _FRAME_MEMO.get() is None
        with frame_memo_scope():
            available_fields(MODEL)
            assert _FRAME_MEMO.get() is not None
        assert _FRAME_MEMO.get() is None

    def test_nested_scope_shares_outer_container(self):
        with frame_memo_scope():
            outer = _FRAME_MEMO.get()
            with frame_memo_scope():
                assert _FRAME_MEMO.get() is outer
            # 内层退出不能提前释放外层的解析结果
            assert _FRAME_MEMO.get() is outer
        assert _FRAME_MEMO.get() is None


class TestFrameBuildDedupesQueries:
    def test_whitelist_queries_do_not_grow_with_card_count(self, superuser, dataset):
        one_card = _make_dashboard(superuser, dataset, 1)
        many_cards = _make_dashboard(superuser, dataset, 6)
        single = _count_queries(WHITELIST_TABLE, lambda: build_dashboard_data_payload(superuser, one_card))
        multi = _count_queries(WHITELIST_TABLE, lambda: build_dashboard_data_payload(superuser, many_cards))
        # 白名单按模型解析：1 张卡与 6 张卡的查询数相同，且不随卡数增长
        assert multi == single
        assert multi <= 2

    def test_screen_frame_dedupes_whitelist(self, superuser, dataset):
        dashboard = _make_dashboard(superuser, dataset, 4)
        screen = Screen.objects.create(
            name="帧级 memo 大屏",
            dashboards=[str(dashboard.pk)],
            refresh=60,
            visibility="shared",
            creator=superuser,
        )
        count = _count_queries(WHITELIST_TABLE, lambda: build_screen_data_payload(superuser, screen, 1, page_index=0))
        assert count <= 2

    def test_dashboard_frame_matches_per_card_execution(self, superuser, dataset):
        """帧内去重不能改变结果：整帧卡片数据与逐卡直接执行逐字节一致。"""
        dashboard = _make_dashboard(superuser, dataset, 4)
        payload = build_dashboard_data_payload(superuser, dashboard)
        refs = collect_dashboard_cards(dashboard, user=superuser)
        datasets = load_datasets(refs)
        expected = {ref["card"]: execute_card(ref, superuser, datasets.get(ref["dataset"])) for ref in refs}
        assert payload["errors"] == []
        assert {card["card"]: card["data"] for card in payload["cards"]} == expected
