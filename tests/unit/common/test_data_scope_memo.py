# -*- coding: utf-8 -*-
"""数据范围解析的两级复用（请求内 memo + 进程级编译缓存）与成员类规则子查询。

``get_filter_queryset`` 历史上每次调用都重新加载授权池并逐条规则重新编译；本文件守护：
同一请求内只解析一次、跨请求复用编译结果、授权变更后立即失效、相对时间规则不进
进程缓存、主管 / 部门管理员类规则不再物化主键列表、菜单范围解析不再每请求回表。
"""

from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from common.core import filter as core_filter
from common.core.data_scope import scope_cache
from common.core.data_scope.menu_scope import _load_list_menu_pk, invalidate_menu_scope_cache, resolve_scope_for_user
from common.core.filter import get_filter_queryset
from common.core.permission_field import user_permission_bundle
from demo.models import Book
from identity.models import DeptManagerAssignment, UserInfo
from server.utils import set_current_request
from system.models import DataPermission

pytestmark = pytest.mark.django_db


def make_rule(field, type_, value="*", match="exact", table="demo.book"):
    return {"table": table, "field": field, "type": type_, "value": value, "match": match}


def make_permission(name, rules, mode=DataPermission.ModeChoices.OR):
    return DataPermission.objects.create(name=name, rules=rules, mode_type=mode)


@pytest.fixture
def books(superuser, normal_user):
    def _make(name, isbn, owner):
        return Book.objects.create(name=name, isbn=isbn, author=isbn, admin=owner, admin2=owner)

    return (
        _make("A", "m1", superuser),
        _make("B", "m2", superuser),
        _make("C", "m3", normal_user),
    )


def _normalized_sql(captured):
    return " ".join(" ".join(query["sql"] for query in captured.captured_queries).split()).upper()


class TestCompileReuse:
    def test_second_request_reuses_compiled_scope(self, normal_user, books, monkeypatch):
        """进程级编译缓存：同一授权池版本下第二个请求不再逐条规则编译。"""
        normal_user.rules.add(make_permission("own", [make_rule("admin", "value.user.id")]))
        spy = mock.Mock(wraps=core_filter.compile_grant)
        monkeypatch.setattr(core_filter, "compile_grant", spy)

        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]
        assert spy.call_count == 1
        assert list(get_filter_queryset(Book.objects.all(), normal_user)) == [books[2]]
        assert spy.call_count == 1

    def test_request_memo_loads_grants_once(self, normal_user, books, monkeypatch):
        """请求内多次调用（过滤后端 + 写侧范围校验）只加载一次授权池。"""
        normal_user.rules.add(make_permission("own", [make_rule("admin", "value.user.id")]))
        spy = mock.Mock(wraps=core_filter._load_grants)
        monkeypatch.setattr(core_filter, "_load_grants", spy)
        set_current_request(SimpleNamespace())
        try:
            queryset = Book.objects.all()
            assert list(get_filter_queryset(queryset, normal_user)) == [books[2]]
            assert list(get_filter_queryset(queryset, normal_user)) == [books[2]]
            assert spy.call_count == 1
        finally:
            set_current_request(None)

    def test_without_request_context_grants_reload_per_call(self, normal_user, books, monkeypatch):
        """无请求上下文（管理命令 / Celery）不做请求级 memo：授权池按版本缓存读取，结果仍正确。"""
        normal_user.rules.add(make_permission("own", [make_rule("admin", "value.user.id")]))
        spy = mock.Mock(wraps=core_filter._load_grants)
        monkeypatch.setattr(core_filter, "_load_grants", spy)
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 1
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 1
        assert spy.call_count == 2

    def test_grant_change_invalidates_compiled_scope(self, normal_user, books):
        grant = make_permission("own", [make_rule("admin", "value.user.id")])
        normal_user.rules.add(grant)
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 1

        grant.rules = [make_rule("admin", "value.all", value="*")]
        grant.save()  # DataPermission post_save → 授权池版本翻转

        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 3

    def test_rule_unbind_invalidates_compiled_scope(self, normal_user, books):
        grant = make_permission("own", [make_rule("admin", "value.all", value="*")])
        normal_user.rules.add(grant)
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 3

        normal_user.rules.remove(grant)  # m2m_changed → 授权池版本翻转

        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0

    def test_relative_time_rule_skips_process_cache(self, normal_user, books):
        """``value.date`` 的取值随当前时间变化：只做请求内 memo，不进进程级缓存。"""
        normal_user.rules.add(
            make_permission("recent", [make_rule("created_time", "value.date", value=-86400, match="gte")])
        )
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 3
        assert len(scope_cache._entries) == 0

    def test_static_rule_enters_process_cache(self, normal_user, books):
        normal_user.rules.add(make_permission("own", [make_rule("admin", "value.user.id")]))
        get_filter_queryset(Book.objects.all(), normal_user).count()
        assert len(scope_cache._entries) == 1

    def test_trial_draft_grants_are_not_memoized(self, normal_user, books):
        """试算草稿（未落库授权）每次调用独立参与编译，不污染请求级 memo 与进程缓存。"""
        from types import SimpleNamespace as Draft

        normal_user.rules.add(
            make_permission("none-for-book", [make_rule("id", "value.all", value="*", table="other")])
        )
        draft = Draft(
            rules=[make_rule("admin", "value.user.id")],
            mode_type=DataPermission.ModeChoices.OR,
            menu_ids=frozenset(),
        )
        set_current_request(SimpleNamespace())
        try:
            assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0
            assert get_filter_queryset(Book.objects.all(), normal_user, extra_grants=[draft]).count() == 1
            assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0
        finally:
            set_current_request(None)
        assert scope_cache._entries == {}


class TestMemberRulesSubquery:
    def test_manager_users_rule_compiles_to_subquery(self, dept, normal_user, superuser, books):
        """「我管理部门的成员」不再把成员主键取回内存：编译成子查询，结果逐项等价。"""
        members = []
        managed_books = []
        for index in range(3):
            member = UserInfo.objects.create_user(username=f"member{index}", password="Test@123456", nickname="成员")
            member.dept = dept
            member.save(update_fields=["dept"])
            members.append(member)
            managed_books.append(
                Book.objects.create(name=f"M{index}", isbn=f"m{index}", author="m", admin=member, admin2=member)
            )
        DeptManagerAssignment.objects.create(dept=dept, user=normal_user)
        normal_user.rules.add(make_permission("managed", [make_rule("admin", "value.manager.user.ids")]))

        with CaptureQueriesContext(connection) as captured:
            queryset = get_filter_queryset(Book.objects.all(), normal_user)
            assert list(queryset) == managed_books

        sql = _normalized_sql(captured)
        assert " IN (SELECT " in sql
        # 成员主键不再物化：过滤条件里没有成批的占位符列表（捕获的 SQL 不含绑定参数，
        # 物化列表会体现为 IN (%s, %s, ...)），结果与成员数无关
        assert " IN (%s, %s" not in sql

    def test_manager_assignment_change_takes_effect_immediately(self, dept, normal_user, superuser, books):
        """解任后立即按新管辖范围取数（任命关系翻转授权池版本，进程内编译结果失效）。"""
        member = UserInfo.objects.create_user(username="member1", password="Test@123456", nickname="成员一")
        member.dept = dept
        member.save(update_fields=["dept"])
        Book.objects.create(name="M", isbn="m9", author="m", admin=member, admin2=member)
        assignment = DeptManagerAssignment.objects.create(dept=dept, user=normal_user)
        normal_user.rules.add(make_permission("managed", [make_rule("admin", "value.manager.user.ids")]))
        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 1

        assignment.delete()

        assert get_filter_queryset(Book.objects.all(), normal_user).count() == 0


class TestMenuScopeWithoutQueries:
    def test_user_own_permission_point_resolves_from_bundle(self, normal_user, role, menu_factory, books):
        """用户自己持有的权限点：权限码取自权限束，解析数据范围不再回表查菜单。"""
        list_perm = menu_factory("list:Book", path="api/demo/book$", method="GET")
        retrieve_perm = menu_factory("retrieve:Book", path="api/demo/book/(?P<pk>[^/.]+)$", method="GET")
        role.menu.add(list_perm, retrieve_perm)
        user_permission_bundle(normal_user)  # 预热权限束
        _load_list_menu_pk("Book")  # 预热 list 权限点映射（进程内短缓存）

        normal_user.menu = retrieve_perm.pk
        with CaptureQueriesContext(connection) as captured:
            scope = resolve_scope_for_user(normal_user)

        assert len(captured.captured_queries) == 0
        assert scope is not None
        assert scope.exact_pks == frozenset({str(retrieve_perm.pk)})
        assert scope.fallback_pks == frozenset({str(list_perm.pk)})

    def test_list_menu_pk_cached_and_invalidated_by_menu_save(self, menu_factory):
        perm = menu_factory("list:Book", path="api/demo/book$", method="GET")
        invalidate_menu_scope_cache()
        assert _load_list_menu_pk("Book") == perm.pk
        with CaptureQueriesContext(connection) as captured:
            assert _load_list_menu_pk("Book") == perm.pk
        assert len(captured.captured_queries) == 0

        perm.name = "list:Renamed"
        perm.save(update_fields=["name"])  # Menu post_save → 进程内映射缓存清空

        assert _load_list_menu_pk("Book") is None

    def test_context_outside_bundle_falls_back_to_database(self, menu_factory):
        """页面 / 目录等不在权限束里的上下文仍走数据库解析。"""
        page = menu_factory("书籍页面", path="/demo/book", menu_type=1, parent=None)
        perm = menu_factory("list:Book", path="api/demo/book$", method="GET", parent=page)

        scope = resolve_scope_for_user(SimpleNamespace(menu=page.pk))

        assert scope is not None
        assert scope.candidate_pks == frozenset({str(perm.pk)})
