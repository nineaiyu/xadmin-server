# -*- coding: utf-8 -*-
"""packages/xadmin-common/common/core/serializers.py 字段权限裁剪单元测试。"""

import asyncio

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from common.core.serializers import BaseModelSerializer, TabsColumn
from common.local import set_current_request
from demo.models import Book
from demo.serializers.book import BookSerializer
from system.models import FieldPermission, ModelLabelField

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


class ListMetaProbeSerializer(BaseModelSerializer):
    """tabs 合并探针：``Meta.fields`` 为 list（不得被就地追加）。"""

    class Meta:
        model = Book
        fields = ["name"]
        tabs = [TabsColumn("更多", ["price"])]


class TupleMetaProbeSerializer(BaseModelSerializer):
    """tabs 合并探针：``Meta.fields`` 为 tuple（不得 append 报错）。"""

    class Meta:
        model = Book
        fields = ("name", "isbn")
        tabs = [TabsColumn("更多", ["price"])]


async def _render(serializer_class, instance):
    return serializer_class(instance).data


ALL_FIELDS = {
    "pk",
    "block",
    "name",
    "isbn",
    "category",
    # 上架审批字段（demo 官方示例轮新增）+ 软删时间戳（回收站抽屉展示）
    "status",
    "on_shelf_time",
    "deleted_at",
    "is_active",
    "author",
    "publisher",
    "contact_phone",
    "theme_color",
    "introduction",
    "publication_date",
    "price",
    "created_time",
    "updated_time",
    "admin",
    "admin2",
    "managers",
    "managers2",
    "avatar",
    "cover",
    "book_file",
    "file",
    "files",
}


@pytest.fixture
def make_request_ctx():
    """构造已进入 thread-local 的请求上下文（BaseModelSerializer 依赖 get_current_request）。

    force_authenticate 必须在 Request 包装前设置到底层 WSGIRequest。
    """

    def _make(user=None, path="/api/demo/book"):
        django_request = factory.get(path)
        if user is not None:
            force_authenticate(django_request, user=user)
        request = Request(django_request, authenticators=[])
        set_current_request(request)
        return request

    return _make


def make_field_tree():
    """构建 demo.book 模型的字段权限标签树（parent=模型名，child=字段名）。"""
    model_field = ModelLabelField.objects.create(
        name="demo.book", label="书籍", field_type=ModelLabelField.FieldChoices.ROLE
    )
    f1 = ModelLabelField.objects.create(
        name="name", label="书名", parent=model_field, field_type=ModelLabelField.FieldChoices.ROLE
    )
    f2 = ModelLabelField.objects.create(
        name="author", label="作者", parent=model_field, field_type=ModelLabelField.FieldChoices.ROLE
    )
    return model_field, [f1, f2]


class TestGetAllowFields:
    def test_without_request_context_fails_closed(self, superuser):
        from demo.models import Book

        book = Book.objects.create(name="无上下文", isbn="ctx-1", author="a", admin=superuser, admin2=superuser)
        assert BookSerializer(book).data == {}

    def test_without_request_context_explicit_ignore_keeps_all(self, superuser):
        from demo.models import Book

        book = Book.objects.create(name="显式豁免", isbn="ctx-2", author="a", admin=superuser, admin2=superuser)
        assert set(BookSerializer(book, ignore_field_permission=True).data.keys()) == ALL_FIELDS

    def test_event_loop_serialization_fails_closed(self, superuser):
        """事件循环线程内没有请求线程的字段收敛，输出同样 fail-closed。"""
        from demo.models import Book

        book = Book.objects.create(name="事件循环", isbn="ctx-3", author="a", admin=superuser, admin2=superuser)
        assert asyncio.run(_render(BookSerializer, book)) == {}

    def test_superuser_sees_all_fields(self, superuser, make_request_ctx):
        make_request_ctx(superuser)
        serializer = BookSerializer()
        assert set(serializer.fields.keys()) == ALL_FIELDS

    def test_fields_restricted_by_request_fields(self, normal_user, make_request_ctx):
        request = make_request_ctx(normal_user)
        request.fields = {"demo.book": {"name", "author", "pk"}}
        serializer = BookSerializer()
        assert set(serializer.fields.keys()) == {"pk", "name", "author"}

    def test_no_field_config_for_model_keeps_nothing(self, normal_user, make_request_ctx):
        request = make_request_ctx(normal_user)
        request.fields = {}
        serializer = BookSerializer()
        assert set(serializer.fields.keys()) == set()

    def test_ignore_field_permission_param_keeps_all(self, normal_user, make_request_ctx):
        request = make_request_ctx(normal_user)
        request.fields = {"demo.book": {"name"}}
        serializer = BookSerializer(ignore_field_permission=True)
        assert set(serializer.fields.keys()) == ALL_FIELDS

    def test_request_ignore_field_permission_flag(self, normal_user, make_request_ctx):
        """权限流程对超管/白名单请求会设置 request.ignore_field_permission。"""
        request = make_request_ctx(normal_user)
        request.fields = {"demo.book": {"name"}}
        request.ignore_field_permission = True
        serializer = BookSerializer()
        assert set(serializer.fields.keys()) == ALL_FIELDS

    def test_field_permission_disabled_keeps_all(self, normal_user, make_request_ctx, settings):
        settings.PERMISSION_FIELD_ENABLED = False
        request = make_request_ctx(normal_user)
        request.fields = {"demo.book": {"name"}}
        serializer = BookSerializer()
        assert set(serializer.fields.keys()) == ALL_FIELDS


class TestFieldPermissionIntegration:
    def test_get_user_field_queryset_via_role(self, normal_user, role, menu_factory, make_request_ctx):
        """角色 -> FieldPermission -> 字段标签 的完整链路。"""
        from common.core.permission import get_user_field_queryset

        menu = menu_factory("p-list", path="api/demo/book$", method="GET")
        role.menu.add(menu)
        model_field, children = make_field_tree()
        fp = FieldPermission.objects.create(role=role, menu=menu)
        fp.field.add(*children)

        data = get_user_field_queryset(normal_user, menu.pk)
        assert data == {"demo.book": {"name", "author"}}

        request = make_request_ctx(normal_user)
        request.fields = data
        serializer = BookSerializer()
        assert set(serializer.fields.keys()) == {"name", "author"}

    def test_list_and_detail_field_permissions_stay_independent(self, normal_user, role, menu_factory):
        """字段权限按精确接口隔离：数据权限的 list 回退不得影响字段白名单。"""
        from common.core.permission import get_user_field_queryset

        list_menu = menu_factory("list:Book", path="api/demo/book$", method="GET")
        detail_menu = menu_factory("retrieve:Book", path=r"api/demo/book/(?P<pk>[^/.]+)$", method="GET")
        _, children = make_field_tree()
        list_fp = FieldPermission.objects.create(role=role, menu=list_menu)
        list_fp.field.add(children[0])  # name
        detail_fp = FieldPermission.objects.create(role=role, menu=detail_menu)
        detail_fp.field.add(children[1])  # author

        assert get_user_field_queryset(normal_user, list_menu.pk) == {"demo.book": {"name"}}
        assert get_user_field_queryset(normal_user, detail_menu.pk) == {"demo.book": {"author"}}


class TestTabsFieldNamesAreInstanceScoped:
    """``Meta.tabs`` 只在实例级并入字段名：不得就地改写类级 ``Meta.fields``。

    历史实现直接 append ``super().get_field_names()`` 的返回值——list 声明时那就是
    ``Meta.fields`` 本身（类属性被实例化过程永久追加），元组声明时直接 AttributeError。
    """

    def test_list_meta_fields_not_mutated(self):
        assert list(ListMetaProbeSerializer().fields) == ["name", "price"]
        assert ListMetaProbeSerializer.Meta.fields == ["name"]

    def test_tuple_meta_fields_with_tabs_does_not_crash(self):
        names = list(TupleMetaProbeSerializer().fields)
        assert "name" in names and "price" in names
        assert TupleMetaProbeSerializer.Meta.fields == ("name", "isbn")
