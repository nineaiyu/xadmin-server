# -*- coding: utf-8 -*-
"""search-columns / search-fields 关联列 choices 行数上限测试。

覆盖：
1. 未超上限（小表）时行为不变，不产生 choices_truncated；
2. 超上限时只返回前 N 条并带出 choices_truncated 标记；
3. 上限可通过系统配置 SEARCH_CHOICES_MAX_COUNT 调整；
4. 显式 cutoff 时沿用调用方行为，不做二次截断；
5. 配置读取失败时的降级行为；
6. search-fields 的截断候选集不再为「预分配列表容量」多查一次 COUNT。
"""

from types import SimpleNamespace

import pytest
from django import forms
from django.db import connection
from django.test.utils import CaptureQueriesContext

from common.core.config import SysConfig
from common.core.fields import BasePrimaryKeyRelatedField, get_search_choices_max_count
from common.core.modelset.metadata import _bounded_search_choices
from identity.models import UserInfo

pytestmark = pytest.mark.django_db

TOTAL_USERS = 230


@pytest.fixture(autouse=True)
def _reset_choices_max_cache():
    """进程内短 TTL 缓存跨测试必须重置，否则 monkeypatch 的配置值不生效"""
    import common.core.fields_related as fields_mod

    fields_mod._CHOICES_MAX_CACHE = {"value": None, "expires": 0.0}
    yield
    fields_mod._CHOICES_MAX_CACHE = {"value": None, "expires": 0.0}


@pytest.fixture
def many_users(db):
    UserInfo.objects.bulk_create(
        [
            UserInfo(username=f"bulk{i:03d}", nickname=f"u{i}", password="md5$unused$hash-for-bulk-creation")  # noqa: S106
            for i in range(TOTAL_USERS)
        ]
    )
    return UserInfo.objects.filter(username__startswith="bulk")


def _field(queryset):
    return BasePrimaryKeyRelatedField(attrs=["pk", "username"], queryset=queryset, many=False)


class TestChoicesMaxCount:
    def test_default_config_value(self):
        assert get_search_choices_max_count() == 200
        assert SysConfig.SEARCH_CHOICES_MAX_COUNT == 200

    def test_small_queryset_not_truncated(self, many_users):
        field = _field(UserInfo.objects.filter(username__in=["bulk000"]))
        field.is_column = True
        choices = field.get_choices()
        assert len(choices) == 1
        assert not getattr(field, "choices_truncated", False)

    def test_large_queryset_truncated(self, many_users):
        """默认上限 200：230 个用户只返回前 200 条，并带截断标记"""
        field = _field(many_users)
        field.is_column = True
        with CaptureQueriesContext(connection) as ctx:
            choices = field.get_choices()

        assert len(choices) == 200
        assert field.choices_truncated is True
        # 序列化成本被截断：SQL 带出 LIMIT 201（200 条 + 1 行用于判定截断）
        assert any("LIMIT 201" in q["sql"] for q in ctx.captured_queries)

    def test_truncation_uses_config_value(self, many_users, monkeypatch):
        monkeypatch.setattr(type(SysConfig), "SEARCH_CHOICES_MAX_COUNT", property(lambda self: 10), raising=False)
        field = _field(many_users)
        field.is_column = True
        choices = field.get_choices()
        assert len(choices) == 10
        assert field.choices_truncated is True

    def test_dict_choices_truncated(self, many_users, monkeypatch):
        """非 column（dict 形式 choices）同样被截断并标记"""
        monkeypatch.setattr(type(SysConfig), "SEARCH_CHOICES_MAX_COUNT", property(lambda self: 10), raising=False)
        field = _field(many_users)
        choices = field.get_choices()
        assert len(choices) == 10
        assert field.choices_truncated is True

    def test_explicit_cutoff_not_overridden(self, many_users):
        field = _field(many_users)
        field.is_column = True
        choices = field.get_choices(cutoff=3)
        assert len(choices) == 3
        assert not getattr(field, "choices_truncated", False)

    def test_config_fallback_on_error(self, monkeypatch):
        """配置读取异常时退回默认值，不影响下拉数据（异常不缓存）"""
        import common.core.fields_related as fields_mod

        monkeypatch.setattr(fields_mod, "_CHOICES_MAX_CACHE", {"value": None, "expires": 0.0})
        monkeypatch.setattr(
            type(SysConfig),
            "SEARCH_CHOICES_MAX_COUNT",
            property(lambda self: (_ for _ in ()).throw(RuntimeError("boom"))),
            raising=False,
        )
        assert get_search_choices_max_count() == 200
        # 再次调用仍不使用缓存的异常结果
        assert get_search_choices_max_count() == 200

    def test_config_value_is_short_lived_cached(self, monkeypatch):
        """同一请求内多个关联字段共享一次配置读取（短 TTL 进程内缓存）"""
        import common.core.fields_related as fields_mod

        monkeypatch.setattr(fields_mod, "_CHOICES_MAX_CACHE", {"value": None, "expires": 0.0})
        assert fields_mod.get_search_choices_max_count() == fields_mod.get_search_choices_max_count()
        assert fields_mod._CHOICES_MAX_CACHE["value"] == 200


class TestSearchFieldsChoicesQueryCount:
    """search-fields 的关联候选集只取行、不为「预分配容量」多发一次 COUNT。

    ``list(iterator)`` 在取迭代器前读 ``__len__`` 预分配容量，而关联字段的 choices
    迭代器（ModelChoiceIterator）把 ``__len__`` 实现成 ``queryset.count()``：候选集
    已按上限切片（LIMIT max+1），截断判定只看实际取回的行数，这条 COUNT 是每个带
    可选关联的过滤字段一次白给的数据库往返（列表页首开 / 元数据接口实测 6 SQL→4 SQL）。
    """

    def _choices_of_model_field(self):
        field = forms.ModelChoiceField(queryset=UserInfo.objects.all(), required=False)
        value = SimpleNamespace(field=field, field_name="owner_id")
        return _bounded_search_choices(value, field.widget, 200, None)

    def test_truncated_candidates_evaluated_without_count(self, many_users):
        with CaptureQueriesContext(connection) as ctx:
            choices, truncated = self._choices_of_model_field()

        # 行为不变：仍截断在上限、仍只多取 1 行用于判定截断、空标签仍被剔除
        assert len(choices) == 200
        assert truncated is True
        assert [choice[1] for choice in choices]  # 每项都带标签
        assert len({str(choice[0]) for choice in choices}) == 200  # 无重复行
        assert any("LIMIT 201" in query["sql"] for query in ctx.captured_queries)
        # 冗余消除：候选集求值不再触发 COUNT
        assert not [query["sql"] for query in ctx.captured_queries if "COUNT(" in query["sql"].upper()]

    def test_choices_values_match_related_rows(self, many_users):
        """显式迭代与 ``list(...)`` 的内容一致（值仍是关联主键，标签仍是展示串）。"""
        choices, _truncated = self._choices_of_model_field()
        field = forms.ModelChoiceField(queryset=UserInfo.objects.all(), required=False)
        expected = [(obj.pk, field.label_from_instance(obj)) for obj in UserInfo.objects.all()[:201]][:200]
        assert choices == expected
