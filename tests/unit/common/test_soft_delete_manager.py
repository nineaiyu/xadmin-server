# -*- coding: utf-8 -*-
"""软删除默认管理器查询集测试（查询集模板复用不得改变过滤与隔离语义）。

覆盖：
1. 默认管理器排除软删除行，``all_objects`` 仍可见——复用不得丢过滤条件；
2. 生成的 SQL 与逐次新建查询集完全一致（模板只省构建，不改查询形状）；
3. 每次调用返回独立查询集：求值结果与追加条件都不外溢到下一次调用；
4. 批量软删除仍只打标记，返回 ``(总数, 按模型明细)``。
"""

import pytest

from common.core.models import SoftDeleteQuerySet
from identity.models import UserRole

pytestmark = pytest.mark.django_db


@pytest.fixture
def roles(db):
    """一个活动角色 + 一个已软删除角色（唯一约束仅作用于未删除行，同名可复用）。"""
    active = UserRole.objects.create(name="活动角色", code="active_role")
    deleted = UserRole.objects.create(name="已删角色", code="deleted_role")
    UserRole.objects.filter(pk=deleted.pk).delete()
    return active, deleted


class TestSoftDeleteDefaultQueryset:
    def test_default_manager_hides_soft_deleted_rows(self, roles):
        active, deleted = roles
        visible = set(UserRole.objects.values_list("pk", flat=True))
        assert active.pk in visible
        assert deleted.pk not in visible
        assert UserRole.all_objects.filter(pk=deleted.pk).exists()

    def test_queryset_sql_matches_freshly_built_queryset(self, roles):
        expected = str(SoftDeleteQuerySet(UserRole, using="default").filter(deleted_at__isnull=True).query)
        assert str(UserRole.objects.all().query) == expected

    def test_each_call_returns_independent_queryset(self, roles):
        first = UserRole.objects.all()
        list(first)  # 求值：结果缓存只属于本次调用
        second = UserRole.objects.all()
        assert second is not first
        assert second._result_cache is None
        assert isinstance(second, SoftDeleteQuerySet)

    def test_filters_do_not_leak_between_calls(self, roles):
        UserRole.objects.filter(code="active_role").first()
        UserRole.objects.filter(code="不存在的编码").exists()
        assert "不存在的编码" not in str(UserRole.objects.all().query)
        assert UserRole.objects.filter(code="active_role").exists()
        assert not UserRole.objects.filter(code="不存在的编码").exists()

    def test_related_declarations_do_not_accumulate(self, roles):
        UserRole.objects.prefetch_related("menu").first()
        assert UserRole.objects.all()._prefetch_related_lookups == ()

    def test_bulk_soft_delete_returns_soft_delete_tuple(self, roles):
        total, per_model = UserRole.objects.filter(code="active_role").delete()
        assert total == 1
        assert per_model[UserRole._meta.label] == 1
        assert UserRole.all_objects.filter(code="active_role").exists()
