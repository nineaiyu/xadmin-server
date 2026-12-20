"""字段权限 × 列表筛选 / 排序 / search-fields 元数据的收敛（common.core.modelset.field_scope）。

背景：序列化器只裁剪输出字段，筛选参数（``?author=...``）、排序参数（``?ordering=phone``）
与 ``search-fields`` 元数据此前不看字段权限——看不到某列的用户仍可按它过滤 / 排序，借
结果集反推字段值。口径：

- 不可见字段的声明过滤器参数被静默丢弃（不报 400，与 DRF 忽略未知过滤参数一致）；
- ``ordering`` 逐项丢弃，全部不可见时回落模型默认序；
- 未映射过滤器（``spm``）、分页参数原样保留；超管 / 字段权限关闭 / 视图 ``ignore_field_scope``
  / 白名单列表端点（``request.ignore_field_permission``）不收敛；
- ``search-fields`` 不下发不可见字段的筛选项与排序选项（独立端点与 ``with_meta=1`` 内联同口径）。
"""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import QueryDict
from django.test import RequestFactory
from rest_framework.request import Request
from rest_framework.test import APIClient

from common.core.modelset.field_scope import (
    allowed_field_names,
    field_out_of_scope,
    filter_param_names,
    hidden_filter_params,
    metadata_field_scope,
    rewrite_ordering,
    scope_applies,
    trim_request_query_params,
)
from demo.models import Book
from demo.views import BookViewSet, BookViewSetFilter
from identity.models import UserInfo, UserRole
from system.models import DataPermission, FieldPermission, Menu, ModelLabelField, SavedListView

pytestmark = pytest.mark.django_db

BOOK_LIST_URL = "/api/demo/book"
SEARCH_FIELDS_URL = f"{BOOK_LIST_URL}/search-fields"
#: name / author / price 三个维度互不重合且与主键序不同——过滤 / 排序是否生效一眼可辨
BOOKS = (
    ("bravo", "ISBN-A", "lukun", 10.0),
    ("charlie", "ISBN-B", "laoshe", 30.0),
    ("alpha", "ISBN-C", "lukun", 20.0),
)
#: scoped_user 对 demo.book 的字段白名单：author / price / created_time 均不可见
VISIBLE = frozenset({"pk", "name", "isbn"})
ALL_PKS = [0, 1, 2]
BY_NAME = [2, 0, 1]
BY_PRICE_DESC = [1, 2, 0]


def new_client(user: Any = None) -> APIClient:
    """独立客户端：附带 User-Agent（ApiLoggingMiddleware 直接读 META，缺失会 500）。"""
    client = APIClient(HTTP_USER_AGENT="pytest-agent")
    if user is not None:
        client.force_authenticate(user=user)
    return client


def _total(resp: Any) -> int:
    return resp.data["data"]["total"]


def _pks(resp: Any, books: list[Book]) -> list[int]:
    """列表响应里的行在 ``books`` 中的下标（与 ALL_PKS / BY_NAME 等常量同口径比较）。"""
    index = {book.pk: order for order, book in enumerate(books)}
    return [index[row["pk"]] for row in resp.data["data"]["results"]]


def _field_keys(payload: Any) -> set[str]:
    """search-fields 载荷（数组）的 key 集合；排序选项条目的 key 恒为 ``ordering``。"""
    return {item["key"] for item in payload}


def _ordering_values(payload: Any) -> set[str]:
    entry = next(item for item in payload if item["key"] == "ordering")
    return {choice["value"] for choice in entry["choices"]}


@pytest.fixture
def scoped_user(normal_user: UserInfo, role: UserRole, menu_factory: Callable[..., Menu]) -> UserInfo:
    """授权 ``list:Book``、仅 ``pk/name/isbn`` 可见、数据范围仅本人书籍的普通用户。"""
    menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
    role.menu.add(menu)
    normal_user.rules.add(
        DataPermission.objects.create(
            name="own",
            rules=[{"table": "demo.book", "field": "admin", "type": "value.user.id", "value": "*", "match": "exact"}],
        )
    )
    parent = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    children = [
        ModelLabelField.objects.create(
            name=name, label=name, parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        for name in sorted(VISIBLE)
    ]
    FieldPermission.objects.create(role=role, menu=menu).field.add(*children)
    return normal_user


@pytest.fixture
def own_books(scoped_user: UserInfo) -> list[Book]:
    """scoped_user 名下的三本书（author / price 对他不可见）。"""
    return [
        Book.objects.create(name=name, isbn=isbn, author=author, price=price, admin=scoped_user, admin2=scoped_user)
        for name, isbn, author, price in BOOKS
    ]


@pytest.fixture
def user_client(api_client: APIClient, scoped_user: UserInfo) -> APIClient:
    api_client.force_authenticate(user=scoped_user)
    return api_client


class TestFilterParamsScopedByFieldPermission:
    """列表筛选：不可见字段的过滤参数被丢弃，可见字段的照常生效。"""

    def test_hidden_filter_param_is_dropped(self, user_client: APIClient, own_books: list[Book]) -> None:
        unfiltered = _pks(user_client.get(BOOK_LIST_URL), own_books)
        assert len(unfiltered) == 3
        # author 不在白名单：按它过滤的结果集必须与不过滤完全一致
        assert _pks(user_client.get(BOOK_LIST_URL, {"author": "lukun"}), own_books) == unfiltered
        # 多值参数整体丢弃：若仍生效这里会是空集
        resp = user_client.get(BOOK_LIST_URL, {"author": ["nobody", "lukun"]})
        assert resp.status_code == 200, resp.data
        assert _pks(resp, own_books) == unfiltered

    def test_allowed_filter_params_still_apply(self, user_client: APIClient, own_books: list[Book]) -> None:
        resp = user_client.get(BOOK_LIST_URL, {"name": "alp"})
        assert _total(resp) == 1 and resp.data["data"]["results"][0]["name"] == "alpha"
        assert _total(user_client.get(BOOK_LIST_URL, {"isbn": "ISBN-B"})) == 1
        # 主键别名：白名单登记 pk 即可按主键过滤
        assert _pks(user_client.get(BOOK_LIST_URL, {"pk": own_books[1].pk}), own_books) == [1]
        # 同一请求里可见过滤器照常生效、隐藏过滤器被丢弃
        assert _pks(user_client.get(BOOK_LIST_URL, {"name": "alp", "author": "nobody"}), own_books) == [2]

    def test_range_subparams_of_hidden_field_are_dropped(
        self, user_client: APIClient, superuser: UserInfo, own_books: list[Book]
    ) -> None:
        """区间过滤器的 ``_after/_before`` 子参数随过滤器一并丢弃（否则隐藏字段仍可被区间探测）。"""
        assert _total(user_client.get(BOOK_LIST_URL, {"created_time_after": "3000-01-01 00:00:00"})) == 3
        assert _total(user_client.get(BOOK_LIST_URL, {"created_time_before": "2000-01-01 00:00:00"})) == 3
        # 超管不收敛：同一参数正常生效
        admin = new_client(superuser)
        assert _total(admin.get(BOOK_LIST_URL, {"created_time_after": "3000-01-01 00:00:00"})) == 0

    def test_unmapped_filter_and_pagination_untouched(self, user_client: APIClient, own_books: list[Book]) -> None:
        """spm（方法过滤器，未映射到模型字段）不收敛：仍走自身的 fail-closed 校验（选择集过期 → 400）。"""
        resp = user_client.get(BOOK_LIST_URL, {"spm": "missing-selection"})
        assert resp.status_code == 400, resp.data
        detail = str(resp.data)
        assert "已过期" in detail or "expired" in detail, detail
        # 分页参数原样保留：隐藏的 author 被丢弃，page / size 仍生效
        resp = user_client.get(BOOK_LIST_URL, {"author": "nobody", "page": 2, "size": 1})
        assert resp.status_code == 200, resp.data
        assert _total(resp) == 3
        assert _pks(resp, own_books) == [1]


class TestOrderingScopedByFieldPermission:
    """排序：``ordering`` 逐项丢弃不可见字段，全部不可见时回落模型默认序。"""

    @pytest.fixture(autouse=True)
    def _sortable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """放开 name / price 的排序声明（BookViewSet 缺省只允许 created_time）；price 不可见。"""
        monkeypatch.setattr(BookViewSet, "ordering_fields", ["name", "price"])

    def test_hidden_term_dropped_and_partially_rewritten(self, user_client: APIClient, own_books: list[Book]) -> None:
        # 仅隐藏字段 → 参数整体移除 → 模型默认序（pk）
        assert _pks(user_client.get(BOOK_LIST_URL, {"ordering": "-price"}), own_books) == ALL_PKS
        # 混合：隐藏项丢弃、可见项保留
        assert _pks(user_client.get(BOOK_LIST_URL, {"ordering": "-price,name"}), own_books) == BY_NAME
        assert _pks(user_client.get(BOOK_LIST_URL, {"ordering": "-name,-price"}), own_books) == BY_NAME[::-1]

    def test_superuser_ordering_applies(self, superuser: UserInfo, own_books: list[Book]) -> None:
        admin = new_client(superuser)
        assert _pks(admin.get(BOOK_LIST_URL, {"ordering": "-price"}), own_books) == BY_PRICE_DESC


class TestSearchFieldsMetadata:
    """search-fields 元数据：独立端点（白名单）与 with_meta=1 内联都不下发不可见字段。"""

    def test_normal_user_gets_trimmed_standalone_and_inline(
        self, api_client: APIClient, scoped_user: UserInfo, own_books: list[Book]
    ) -> None:
        api_client.force_authenticate(user=scoped_user)
        standalone = api_client.get(SEARCH_FIELDS_URL)
        assert standalone.status_code == 200, standalone.data
        # 仅剩可见字段的筛选项；唯一的排序字段 created_time 不可见 → ordering 条目整个省略
        assert _field_keys(standalone.data["data"]) == {"name", "isbn"}
        inline = api_client.get(f"{BOOK_LIST_URL}?with_meta=1&no_cache=1")
        assert inline.status_code == 200, inline.data
        assert _field_keys(inline.data["data"]["search_fields"]) == {"name", "isbn"}

    def test_superuser_gets_hidden_fields_and_ordering(self, auth_client: APIClient) -> None:
        keys = _field_keys(auth_client.get(SEARCH_FIELDS_URL).data["data"])
        assert {"name", "isbn", "author", "publisher", "ordering"} <= keys

    def test_ordering_choices_keep_visible_fields_only(
        self, api_client: APIClient, scoped_user: UserInfo, superuser: UserInfo, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(BookViewSet, "ordering_fields", ["name", "price"])
        api_client.force_authenticate(user=scoped_user)
        resp = api_client.get(f"{SEARCH_FIELDS_URL}?no_cache=1")
        assert resp.status_code == 200, resp.data
        assert _ordering_values(resp.data["data"]) == {"name", "-name"}
        admin = new_client(superuser)
        assert _ordering_values(admin.get(f"{SEARCH_FIELDS_URL}?no_cache=1").data["data"]) == {
            "name",
            "-name",
            "price",
            "-price",
        }


class TestScopeNotApplied:
    """不收敛的情形：超管 / 字段权限关闭 / 视图 opt-out / 白名单列表端点。"""

    def test_superuser_filters_apply(self, superuser: UserInfo, own_books: list[Book]) -> None:
        admin = new_client(superuser)
        assert _pks(admin.get(BOOK_LIST_URL, {"author": "lukun"}), own_books) == [0, 2]
        assert _total(admin.get(BOOK_LIST_URL, {"author": "nobody"})) == 0

    def test_field_permission_disabled(
        self, api_client: APIClient, scoped_user: UserInfo, own_books: list[Book], settings: Any
    ) -> None:
        settings.PERMISSION_FIELD_ENABLED = False
        api_client.force_authenticate(user=scoped_user)
        assert _total(api_client.get(BOOK_LIST_URL, {"author": "nobody"})) == 0
        assert _total(api_client.get(BOOK_LIST_URL, {"name": "alp"})) == 1
        keys = _field_keys(api_client.get(SEARCH_FIELDS_URL).data["data"])
        assert {"author", "ordering"} <= keys

    def test_ignore_field_scope_keeps_old_behaviour(
        self, api_client: APIClient, scoped_user: UserInfo, own_books: list[Book], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """视图声明 ``ignore_field_scope = True``：隐藏字段仍可过滤 / 排序（视图自担字段可见性）。"""
        monkeypatch.setattr(BookViewSet, "ignore_field_scope", True)
        monkeypatch.setattr(BookViewSet, "ordering_fields", ["name", "price"])
        api_client.force_authenticate(user=scoped_user)
        assert _total(api_client.get(BOOK_LIST_URL, {"author": "nobody"})) == 0
        assert _pks(api_client.get(BOOK_LIST_URL, {"ordering": "-price"}), own_books) == BY_PRICE_DESC

    def test_whitelisted_list_endpoint_keeps_filters(self, api_client: APIClient, normal_user: UserInfo) -> None:
        """白名单列表端点（我的视图）的输出本就不裁剪字段，筛选参数同样不收敛。"""
        SavedListView.objects.create(owner=normal_user, page_key="/page/a", name="视图A")
        SavedListView.objects.create(owner=normal_user, page_key="/page/b", name="视图B")
        api_client.force_authenticate(user=normal_user)
        resp = api_client.get("/api/system/saved-views", {"page_key": "/page/a"})
        assert resp.status_code == 200, resp.data
        assert _total(resp) == 1


class TestFieldScopeHelpers:
    """纯函数：主键规则 / dunder lookup / 未映射过滤器 / 参数名解析 / ordering 改写。"""

    def test_pk_alias_rule(self) -> None:
        pk_name = Book._meta.pk.name
        assert field_out_of_scope(Book, "pk", {"pk"}) is False
        assert field_out_of_scope(Book, "pk", {pk_name}) is False
        assert field_out_of_scope(Book, pk_name, {"pk"}) is False
        assert field_out_of_scope(Book, "pk", {"name"}) is True
        assert field_out_of_scope(Book, "pk", set()) is True

    def test_dunder_lookups_follow_root_field(self) -> None:
        assert field_out_of_scope(Book, "name__icontains", {"name"}) is False
        assert field_out_of_scope(Book, "name__icontains", {"isbn"}) is True
        assert field_out_of_scope(Book, "managers__username", {"managers"}) is False
        assert field_out_of_scope(Book, "author__name", {"name"}) is True

    def test_unmapped_filters_untouched(self) -> None:
        assert field_out_of_scope(Book, "spm", set()) is False
        assert field_out_of_scope(Book, "some_annotation", set()) is False
        assert field_out_of_scope(Book, "", set()) is False
        assert field_out_of_scope(Book, "name", None) is False  # None = 不裁剪

    def test_filter_param_names_include_widget_subparams(self) -> None:
        base = BookViewSetFilter.base_filters
        assert filter_param_names("name", base["name"]) == ["name"]
        assert filter_param_names("created_time", base["created_time"]) == [
            "created_time",
            "created_time_after",
            "created_time_before",
        ]

    def test_hidden_filter_params(self) -> None:
        params = {
            "name": "x",
            "author": "y",
            "created_time_after": "z",
            "spm": "k",
            "page": "2",
            "pk": "1",
            "isbn": "i",
        }
        visible: set[str] = set(VISIBLE)
        nothing: set[str] = set()
        assert hidden_filter_params(params, BookViewSetFilter, Book, visible) == ["author", "created_time_after"]
        # spm 未映射、page 不是过滤器：任何可见集合下都不动
        assert hidden_filter_params(params, BookViewSetFilter, Book, nothing) == [
            "name",
            "author",
            "created_time_after",
            "pk",
            "isbn",
        ]
        assert hidden_filter_params(params, BookViewSetFilter, Book, None) == []

    def test_rewrite_ordering(self) -> None:
        assert rewrite_ordering("-price,name", Book, set(VISIBLE)) == "name"
        assert rewrite_ordering("-price,unknown", Book, set(VISIBLE)) == "unknown"
        assert rewrite_ordering("-price", Book, set(VISIBLE)) == ""
        assert rewrite_ordering("name,-pk", Book, set(VISIBLE) | {Book._meta.pk.name}) is None
        assert rewrite_ordering("-price,name", Book, None) is None

    def test_scope_applies(self, normal_user: UserInfo, superuser: UserInfo, settings: Any) -> None:
        assert scope_applies(SimpleNamespace(user=normal_user)) is True
        assert scope_applies(SimpleNamespace(user=superuser)) is False
        assert scope_applies(SimpleNamespace(user=AnonymousUser())) is False
        assert scope_applies(None) is False
        # 白名单 / 超管请求的豁免标记：输出不裁剪，筛选面也不收敛
        assert scope_applies(SimpleNamespace(user=normal_user, ignore_field_permission=True)) is False
        settings.PERMISSION_FIELD_ENABLED = False
        assert scope_applies(SimpleNamespace(user=normal_user)) is False

    def test_allowed_field_names_source(
        self, normal_user: UserInfo, superuser: UserInfo, role: UserRole, menu_factory: Callable[..., Menu]
    ) -> None:
        """已装载（含空字典）→ 端点精确白名单；未装载才回退用户对模型可见字段的并集；超管不裁剪。"""
        menu = menu_factory("retrieve:Book", path=r"api/demo/book/(?P<pk>[^/.]+)$", method="GET")
        role.menu.add(menu)
        parent = ModelLabelField.objects.create(
            name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
        )
        author = ModelLabelField.objects.create(
            name="author", label="作者", parent=parent, field_type=ModelLabelField.FieldChoices.ROLE
        )
        FieldPermission.objects.create(role=role, menu=menu).field.add(author)

        assert allowed_field_names(SimpleNamespace(fields=None, user=normal_user), "demo.book") == {"author"}
        # 已装载空字典 = 本端点白名单为空（序列化器同口径输出零字段）：筛选面同样为空集
        assert allowed_field_names(SimpleNamespace(fields={}, user=normal_user), "demo.book") == set()
        assert allowed_field_names(SimpleNamespace(fields={"demo.book": {"name"}}, user=normal_user), "demo.book") == {
            "name"
        }
        assert (
            allowed_field_names(SimpleNamespace(fields={"other.model": {"x"}}, user=normal_user), "demo.book") == set()
        )
        assert allowed_field_names(SimpleNamespace(fields=None, user=superuser), "demo.book") is None

    def test_metadata_scope_ignores_whitelist_flag(self, normal_user: UserInfo) -> None:
        """search-fields 自身被白名单放行，但它下发的是列表的筛选面：豁免标记不参与判定。"""
        request = SimpleNamespace(user=normal_user, ignore_field_permission=True, fields={"demo.book": {"name"}})
        hidden = metadata_field_scope(BookViewSet(), request)
        assert hidden("author") is True and hidden("name") is False
        assert metadata_field_scope(BookViewSet(), SimpleNamespace(user=AnonymousUser()))("author") is False


class TestTrimRequestQueryParams:
    """查询串改写：仅在确有参数被丢弃时才复制并回写底层 ``GET``。"""

    @staticmethod
    def _request(params: dict[str, Any]) -> Request:
        request = Request(RequestFactory().get(BOOK_LIST_URL, params))
        request.fields = {"demo.book": set(VISIBLE)}
        return request

    def test_noop_keeps_original_get(self, normal_user: UserInfo) -> None:
        request = self._request({"name": "alp", "page": "2", "ordering": "name"})
        request.user = normal_user
        original = request._request.GET
        trim_request_query_params(BookViewSet(), request)
        assert request._request.GET is original

    def test_drops_hidden_params_and_rewrites_ordering(self, normal_user: UserInfo) -> None:
        request = self._request({"name": "alp", "author": ["x", "y"], "ordering": "-price,name", "page": "2"})
        request.user = normal_user
        original = request._request.GET
        trim_request_query_params(BookViewSet(), request)
        assert isinstance(request.query_params, QueryDict)
        assert request.query_params.dict() == {"name": "alp", "ordering": "name", "page": "2"}
        # 原参数对象不动（中间件等早先持有的引用不受影响）
        assert original.getlist("author") == ["x", "y"]

    def test_all_hidden_ordering_removes_param(self, normal_user: UserInfo) -> None:
        request = self._request({"ordering": "-price", "isbn": "ISBN-A"})
        request.user = normal_user
        trim_request_query_params(BookViewSet(), request)
        assert request.query_params.dict() == {"isbn": "ISBN-A"}

    def test_output_serializer_ignoring_field_permission_keeps_filters(
        self, normal_user: UserInfo, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """输出侧序列化器声明 ``ignore_field_permission = True``（自管字段面，如动态表单提交）：
        筛选面与筛选元数据都不按字段白名单裁剪，否则普通用户的声明过滤器会被静默丢弃。"""
        from demo.serializers.book import BookSerializer

        class _IgnoringSerializer(BookSerializer):
            ignore_field_permission = True

        monkeypatch.setattr(BookViewSet, "list_serializer_class", _IgnoringSerializer, raising=False)
        request = self._request({"author": "x", "ordering": "-price", "name": "alp"})
        request.user = normal_user

        trim_request_query_params(BookViewSet(), request)

        assert request.query_params.dict() == {"author": "x", "ordering": "-price", "name": "alp"}
        hidden = metadata_field_scope(BookViewSet(), request)
        assert hidden("author") is False and hidden("price") is False
