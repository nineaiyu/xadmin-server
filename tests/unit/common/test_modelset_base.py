# -*- coding: utf-8 -*-
"""BaseViewSet / 组合 Action 的边界单测（拆分护航）。

覆盖 modelset 核心装配行为，这些行为在拆分重构前后必须保持一致：
- action 级 serializer 选择（{action}_serializer_class）
- 导出接口绕过分页
- select_related / prefetch_related 自动推断开关
- 响应缓存 key 规则与 invalid_cache
- run_view_by_celery_task 的同步直执分支
"""

import json

import pytest
from django.test import RequestFactory
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.utils import encoders

from common.core.modelset import (
    BaseModelSet,
    CacheDetailResponseMixin,
    CacheListResponseMixin,
    run_view_by_celery_task,
)
from common.decorators import cache_response
from demo.models import Book
from demo.serializers.book import BookSerializer
from demo.views import BookViewSet

pytestmark = pytest.mark.django_db


@pytest.fixture
def view():
    view = BookViewSet()
    view.action = "list"
    return view


class TestActionSerializerClass:
    def test_action_specific_serializer_wins(self):
        class AltSerializer(BookSerializer):
            pass

        class TestViewSet(BaseModelSet):
            queryset = Book.objects.all()
            serializer_class = BookSerializer
            list_serializer_class = AltSerializer

        view = TestViewSet()
        view.action = "list"
        assert view.get_serializer_class() is AltSerializer

    def test_fallback_to_default_serializer(self):
        class TestViewSet(BaseModelSet):
            queryset = Book.objects.all()
            serializer_class = BookSerializer

        view = TestViewSet()
        view.action = "retrieve"
        assert view.get_serializer_class() is BookSerializer


class TestInlineMetadataActionScope:
    """with_meta=1 内联元数据必须按元数据 action 求值。

    get_serializer_class 按 ``{action}_serializer_class`` 派发；list 请求下若不在
    元数据 action 名下求值，会命中 list_serializer_class。列表序列化器的 read_only
    口径与表单不同（角色页 ListRoleSerializer.menu 只读），前端 RePlusPage 会因此
    丢掉表单列并在新增/编辑弹层报错。
    """

    @staticmethod
    def _fetch(viewset_cls, action_map, path, superuser):
        request = APIRequestFactory().get(path)
        force_authenticate(request, user=superuser)
        response = viewset_cls.as_view(action_map)(request)
        assert response.status_code == 200, response.data
        return json.loads(json.dumps(response.data["data"], cls=encoders.JSONEncoder))

    def test_inline_metadata_matches_standalone_endpoint(self, superuser):
        class ReadOnlyNameSerializer(BookSerializer):
            """列表口径：name 只读（模拟 ListRoleSerializer 收窄表单列）。"""

            name = serializers.CharField(read_only=True)

        class TestViewSet(BookViewSet):
            list_serializer_class = ReadOnlyNameSerializer

        standalone = self._fetch(TestViewSet, {"get": "search_columns"}, "/api/demo/book/search-columns", superuser)
        inline = self._fetch(TestViewSet, {"get": "list"}, "/api/demo/book?with_meta=1", superuser)

        def normalize(payload):
            # default 可能按调用时刻生成（如 publication_date 默认当前时间），跨调用不可比
            return [{k: v for k, v in item.items() if k != "default"} for item in payload]

        assert normalize(inline["search_columns"]) == normalize(standalone)
        read_only = {item["key"]: item.get("read_only", False) for item in inline["search_columns"]}
        assert read_only["name"] is False
        assert inline["search_fields"]


class TestPaginateExportBypass:
    def _request(self, path, params=None):
        http_request = APIRequestFactory().get(path, params)
        return Request(http_request)

    def test_export_data_bypasses_pagination(self, view):
        view.action = "export_data"
        view.request = self._request("/api/demo/book/export-data", {"type": "xlsx"})
        assert view.paginate_queryset(Book.objects.none()) is None

    def test_export_data_default_format_bypasses_pagination(self, view):
        """缺省导出（不传 type，服务端按 xlsx 渲染）同样必须全量，不得被分页截断。"""
        view.action = "export_data"
        view.request = self._request("/api/demo/book/export-data")
        assert view.paginate_queryset(Book.objects.none()) is None

    def test_list_request_still_paginates(self, view):
        view.request = self._request("/api/demo/book")
        page = view.paginate_queryset(Book.objects.none())
        assert page is not None


class TestGetObjectInvalidPk:
    """详情路由非法主键：归一为可读 400（不是 500），覆盖 UUID 与自增主键两类模型。

    DRF 的 get_object 把 URL 主键原样交给 filter()：UUID 主键抛 Django ValidationError、
    自增主键抛 ValueError，都在查询集求值前发生，内置处理器兜不住 → 500。
    本仓统一异常处理器把 Http404 归一为 400（与「合法但不存在」同口径），故断言 400。
    """

    def test_uuid_pk_endpoint_returns_400(self, auth_client):
        assert auth_client.get("/api/identity/dept/not-a-uuid").status_code == 400

    def test_uuid_pk_second_endpoint_returns_400(self, auth_client):
        assert auth_client.get("/api/identity/role/123").status_code == 400

    def test_numeric_pk_endpoint_returns_400(self, auth_client):
        assert auth_client.get("/api/demo/book/not-a-number").status_code == 400

    def test_valid_but_missing_pk_keeps_existing_semantics(self, auth_client):
        """合法但不存在的 UUID 仍是「查不到」语义（与本仓 Http404→400 口径一致）。"""
        assert auth_client.get("/api/identity/dept/00000000-0000-0000-0000-000000000000").status_code == 400

    def test_update_route_with_audit_diff_whitelisted_model(self, auth_client, monkeypatch):
        """审计 diff 白名单模型的改路由同样 400：非法主键在 diff 快照之前就被归一。"""
        from common.core.config import SysConfig

        monkeypatch.setattr(
            type(SysConfig), "AUDIT_DIFF_MODELS", property(lambda self: ["identity.DeptInfo"]), raising=False
        )
        assert auth_client.patch("/api/identity/dept/not-a-uuid", {"name": "x"}, format="json").status_code == 400


class TestRecycleBinGuard:
    """回收站 purge/restore：影响面守卫复用 + pks 类型规范化 + 逐行失败不毒化整批。"""

    @staticmethod
    def _view(request):
        view = BookViewSet()
        view.action = "recycle_purge"
        view.request = request
        view.kwargs = {}
        view.format_kwarg = None
        return view

    @staticmethod
    def _delete_request(pks, user):
        from rest_framework.parsers import JSONParser
        from rest_framework.request import Request

        factory = APIRequestFactory()
        raw = factory.delete(
            "/api/demo/book/recycle/purge",
            {"pks": pks},
            format="json",
        )
        request = Request(raw, parsers=[JSONParser()])
        request.user = user
        return request

    @staticmethod
    def _restore_request(pks, user):
        from rest_framework.parsers import JSONParser
        from rest_framework.request import Request

        factory = APIRequestFactory()
        raw = factory.patch("/api/demo/book/recycle/restore", {"pks": pks}, format="json")
        request = Request(raw, parsers=[JSONParser()])
        request.user = user
        return request

    @staticmethod
    def _make_book(name, isbn, superuser):
        from file.models import UploadFile

        upload = UploadFile.objects.create(
            filename="cover.png", filesize=1, mime_type="image/png", md5sum=name, creator=superuser
        )
        return Book.objects.create(name=name, isbn=isbn, author="a", admin=superuser, admin2=superuser, file=upload)

    def test_pks_shape_is_parsed_strictly(self):
        """入参三态：非法一律报错（绝不归一为空列表——purge 会当成「清扫全部超期」）。"""
        import types

        from common.core.modelset.recycle import _parse_pks

        def parse(body, required=True):
            return _parse_pks(types.SimpleNamespace(data=body), Book, required=required)

        pk_field = Book._meta.pk
        valid_pk = 1 if "AutoField" in pk_field.get_internal_type() else "00000000-0000-0000-0000-000000000001"
        assert parse({"pks": [valid_pk]})[0] == [pk_field.to_python(valid_pk)]
        # 非对象体 / 非数组 / 空数组 / 非法主键 / 空值：全部拒绝
        for body in ("raw", {"a": 1}, {"pks": "pk1"}, {"pks": []}, {"pks": ["not-a-uuid"]}, {"pks": [None]}):
            pks, error = parse(body)
            assert pks is None and error is not None, body
        # 未提供 pks：required=False 视为「保留期清扫」语义
        assert parse({}, required=False) == (None, None)

    def test_restore_rejects_non_list_pks(self, db):
        from common.core.response import ApiResponse

        request = self._restore_request({"a": 1}, type("U", (), {"pk": 1, "username": "t"})())
        view = self._view(request)
        view.action = "recycle_restore"
        resp = view.recycle_restore(request)
        assert isinstance(resp, ApiResponse)
        assert resp.data["code"] == 1004

    def test_purge_requires_impact_confirmation_for_guarded_models(self, superuser, monkeypatch):
        import pytest
        from rest_framework.exceptions import ValidationError

        from audit.utils import impact as impact_mod

        book = self._make_book("守卫书", "g1", superuser)
        book.delete()
        monkeypatch.setattr(impact_mod, "guarded_models", lambda: {"demo.book"})
        monkeypatch.setattr(
            impact_mod,
            "impact_for_many",
            lambda instances: {"has_impact": True, "totals": [{"model": "demo.other", "count": 2}]},
        )
        request = self._delete_request([str(book.pk)], superuser)
        with pytest.raises(ValidationError):
            self._view(request).recycle_purge(request)
        confirmed = self._delete_request([str(book.pk)], superuser)
        confirmed.data["impact_confirmed"] = "true"
        self._view(confirmed).recycle_purge(confirmed)
        assert Book.all_objects.filter(pk=book.pk).exists() is False

    def test_purge_rowwise_failure_keeps_batch(self, superuser, monkeypatch):
        from django.db.utils import IntegrityError

        kept = self._make_book("约束书", "g2", superuser)
        purged = self._make_book("可清书", "g3", superuser)
        kept.delete()
        purged.delete()
        original = Book.hard_delete

        def flaky_hard_delete(self):
            if self.pk == kept.pk:
                raise IntegrityError("protected reference")
            return original(self)

        monkeypatch.setattr(Book, "hard_delete", flaky_hard_delete)
        request = self._delete_request([str(kept.pk), str(purged.pk)], superuser)
        resp = self._view(request).recycle_purge(request)
        assert "1" in resp.data["detail"]
        assert Book.all_objects.filter(pk=kept.pk).exists() is True
        assert Book.all_objects.filter(pk=purged.pk).exists() is False


class TestOptimizeQueryset:
    def test_auto_infer_on_list_action(self, view):
        qs = view.optimize_queryset(Book.objects.all())
        # BookSerializer: admin/admin2/file 为 FK，managers/managers2 为 M2M；
        # 自动推断的 M2M 走 to_attr 预取（省掉逐对象重建关联管理器）
        from django.db.models import Prefetch

        from common.core.fields_related import M2M_PREFETCH_ATTR_PREFIX

        prefetches = [item for item in qs._prefetch_related_lookups if isinstance(item, Prefetch)]
        managers = [item for item in prefetches if item.prefetch_through == "managers"]
        assert len(managers) == 1
        assert managers[0].to_attr == M2M_PREFETCH_ATTR_PREFIX + "managers"

    def test_auto_infer_disabled_by_action(self, view):
        view.action = "create"
        qs = view.optimize_queryset(Book.objects.all())
        assert not qs._prefetch_related_lookups
        assert not qs.query.select_related

    def test_auto_infer_disabled_by_flag(self, view):
        view.auto_prefetch_related = False
        qs = view.optimize_queryset(Book.objects.all())
        assert not qs._prefetch_related_lookups
        assert not qs.query.select_related

    def test_explicit_fields_apply_to_all_actions(self, view):
        view.action = "create"
        view.select_related_fields = ("admin2",)
        qs = view.optimize_queryset(Book.objects.all())
        assert "admin2" in qs.query.select_related

    def test_non_queryset_passthrough(self, view):
        plain = [1, 2, 3]
        assert view.optimize_queryset(plain) is plain


class TestCacheMixins:
    def test_detail_cache_key_and_invalid(self, monkeypatch):
        calls = []
        monkeypatch.setattr(cache_response, "invalid_cache", lambda key: calls.append(key))

        class BookDetailView(CacheDetailResponseMixin):
            pass

        BookDetailView.invalid_cache("9")
        assert calls == ["BookDetailView_retrieve_9", "BookDetailView_get_9"]

    def test_list_cache_key_and_invalid(self, monkeypatch):
        calls = []
        monkeypatch.setattr(cache_response, "invalid_cache", lambda key: calls.append(key))

        class BookListView(CacheListResponseMixin):
            def list(self, request, *args, **kwargs):
                return []

        BookListView.invalid_cache("7", methods=[])
        assert calls == []

        mixin = BookListView()
        request_1 = Request(RequestFactory().get("/api/demo/book?page=1"))
        request_1.user = type("U", (), {"pk": 7})()
        request_2 = Request(RequestFactory().get("/api/demo/book?page=2"))
        request_2.user = type("U", (), {"pk": 7})()
        key_1 = mixin.get_cache_key(mixin, BookListView.list, request_1, (), {})
        key_2 = mixin.get_cache_key(mixin, BookListView.list, request_2, (), {})
        assert key_1.startswith("BookListView_list_7_")
        assert key_1 != key_2


class TestRunViewByCeleryTask:
    def test_task_false_returns_none(self, view, rf):
        request = Request(rf.get("/api/demo/book/import-data", {"task": "false"}))
        assert run_view_by_celery_task(view, request, {}, [{"name": "x"}]) is None
        assert run_view_by_celery_task(view, request, {}, [{"name": "x"}], batch_length=10) is None

    def test_broker_meta_is_whitelisted_without_credentials(self, view, rf, monkeypatch):
        """任务 meta 白名单化：Authorization/Cookie 等凭证不得入 broker，且不污染原请求。"""
        from common.core.modelset.import_export.celery_utils import background_task_view_set_job

        captured = []
        monkeypatch.setattr(
            "common.core.modelset.import_export.celery_utils.has_active_celery_worker",
            lambda: True,
        )
        monkeypatch.setattr(
            background_task_view_set_job,
            "apply_async",
            lambda *args, **kwargs: captured.append(kwargs) or type("R", (), {"id": "1"})(),
        )
        view.action_map = {"post": view.import_data}
        raw = rf.post("/api/demo/book/import-data?task=true", data={"x": "1"})
        raw.META["HTTP_AUTHORIZATION"] = "Bearer secret-token"
        raw.META["HTTP_COOKIE"] = "sessionid=secret-cookie"
        request = Request(raw)
        request.user = type("U", (), {"pk": 9})()
        resp = run_view_by_celery_task(view, request, {}, [{"name": "x"}])
        assert resp is not None
        assert len(captured) == 1
        meta = captured[0]["args"][1]
        assert meta["user_pk"] == 9
        assert meta["action"] == "list"
        assert "task_id" in meta and "task_index" in meta and "task_count" in meta
        for leaked in ("HTTP_AUTHORIZATION", "HTTP_COOKIE", "HTTP_X_CSRFTOKEN"):
            assert leaked not in meta, f"凭证键 {leaked} 不得进入 broker meta"
        # 原请求的 META 不被任务分片键污染（旧行为是原地写入 task_id/task_index）
        assert "task_id" not in raw.META and "task_index" not in raw.META


class TestImportExportComposition:
    def test_import_export_actions_registered(self):
        """BookViewSet(BaseModelSet, ImportExportDataAction) 组合下 import/export action 可用。"""
        assert callable(getattr(BookViewSet, "import_data", None))
        assert callable(getattr(BookViewSet, "export_data", None))
        assert "import-data" in BookViewSet.import_data.url_path
        assert "export-data" in BookViewSet.export_data.url_path


class TestPartialDispatchNoSyncFallback:
    def test_failure_after_partial_submit_does_not_fall_back(self, view, rf, monkeypatch):
        """分片提交中途失败：已投递分片会被执行，回落同步会整批重复导入。"""
        from common.core.modelset.import_export.celery_utils import background_task_view_set_job

        monkeypatch.setattr(
            "common.core.modelset.import_export.celery_utils.has_active_celery_worker",
            lambda: True,
        )
        calls = []

        def flaky(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("broker blip")
            return type("R", (), {"id": "1"})()

        monkeypatch.setattr(background_task_view_set_job, "apply_async", flaky)
        view.action_map = {"post": view.import_data}
        request = Request(rf.post("/api/demo/book/import-data?task=true", data={"x": "1"}))
        request.user = type("U", (), {"pk": 9})()

        resp = run_view_by_celery_task(view, request, {}, [{"name": str(i)} for i in range(3)], batch_length=1)

        assert resp is not None, "已投递分片后不得回落同步导入（会重复导入）"
        assert resp.data["code"] == 1001
        assert len(calls) == 2
