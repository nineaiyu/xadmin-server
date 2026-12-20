# -*- coding: utf-8 -*-
"""BaseViewSet 查询优化测试（自动 select_related / prefetch_related 消除 N+1）。

覆盖：
1. 自动推断：FK -> select_related，M2M -> prefetch_related，仅输出 pk 的字段不处理；
2. optimize_queryset 的 action 白名单、显式声明、开关行为；
3. 列表接口 SQL 数量不随行数线性增长，且优化前后响应数据一致。
"""

import pytest
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from audit.models import UserLoginLog
from audit.views.admin.loginlog import LoginLogViewSet
from common.local import set_current_request
from identity.models import UserInfo
from identity.views.admin.user import UserViewSet

pytestmark = pytest.mark.django_db

USER_URL = "/api/identity/user"
LOGIN_LOG_URL = "/api/audit/logs/login"


def _prefetch_names(queryset):
    """预取声明里的关联路径名（``Prefetch`` 对象取 ``prefetch_through``，字符串原样）。"""
    return {getattr(item, "prefetch_through", item) for item in queryset._prefetch_related_lookups}


@pytest.fixture
def user_page(db, dept, role, superuser):
    """一页业务数据：5 个带部门/角色的用户（superuser 也挂上部门/角色，保证每行都有 3 个关联查询），
    前 3 个用户各有 2 条 websocket 登录日志。"""
    superuser.dept = dept
    superuser.save(update_fields=["dept"])
    superuser.roles.add(role)
    users = [superuser]
    for i in range(5):
        user = UserInfo.objects.create(
            username=f"user{i:02d}",
            nickname=f"用户{i:02d}",
            password=make_password("Xadmin@123456"),
            dept=dept,
        )
        user.roles.add(role)
        users.append(user)
        if i < 3:
            for seq in range(2):
                UserLoginLog.objects.create(
                    creator=user,
                    ipaddress="127.0.0.1",
                    channel_name=f"channel-{user.username}-{seq}",
                    login_type=UserLoginLog.LoginTypeChoices.WEBSOCKET,
                )
    return users


class TestSerializerRelatedFieldsInference:
    def test_user_viewset_inference(self):
        view = UserViewSet()
        view.action = "list"
        select_fields, prefetch_fields = view.get_serializer_related_fields()
        assert select_fields == ["dept"]
        # posts（岗位）与 roles/rules 同为多对多关联字段，预取口径一致
        assert prefetch_fields == ["roles", "posts", "rules"]

    def test_login_log_viewset_inference(self):
        view = LoginLogViewSet()
        view.action = "list"
        select_fields, prefetch_fields = view.get_serializer_related_fields()
        assert select_fields == ["creator"]
        assert prefetch_fields == []

    def test_inference_cached_on_view_instance(self):
        view = UserViewSet()
        view.action = "list"
        assert view.get_serializer_related_fields() == view.get_serializer_related_fields()
        assert view._serializer_related_fields[0] == ["dept"]


class TestRelatedFieldsInferenceClassCache:
    """预取推断按「序列化器类 + 字段面指纹」复用：列表热路径每请求省一次完整实例化。

    推断必须实例化一次序列化器（构建全部字段并绑定字典字段，实测约 2ms/次），结果只取决于
    序列化器类与「决定字段面的请求维输入」。指纹覆盖字段权限白名单 / ``?fields=`` /
    应用字段授权 / 字段权限开关 / 超管豁免，因此同指纹必同字段面：不同权限集合的请求各走
    各的缓存条目——漏取会把被收窄字段退化成 N+1，多取则是多余查询。缓存只决定「预取哪些
    关联」，序列化输出仍由各请求自己的字段权限裁决（越权守护见
    ``test_serialized_output_not_affected_by_prefetch_cache``）。
    """

    @staticmethod
    def _request(user, params=None, whitelist=None, grant=None):
        request = RequestFactory().get("/api/identity/user", params or {})
        # BaseViewSet.get_serializer 走 DRF 口径读 query_params；RequestFactory 是
        # WSGIRequest，这里补同源视图，避免测试请求形态差异导致推断分支不一致。
        request.query_params = request.GET
        request.user = user
        if whitelist is not None:
            request.fields = {"identity.userinfo": set(whitelist)}
        if grant is not None:
            request.api_grant_fields = {"identity.userinfo": set(grant)}
        return request

    @staticmethod
    def _view(request):
        view = UserViewSet()
        view.action = "list"
        view.request = request
        # 序列化器实例化读 thread-local 请求：运行时由 IsAuthenticated 写入同一对象，
        # 单测里需手动同源，否则指纹与实际推断所用的字段面不一致
        set_current_request(request)
        return view

    @staticmethod
    def _count_inference(monkeypatch):
        """记录推断次数：被缓存命中时不会进入实例化。"""
        calls = []
        original = UserViewSet._infer_serializer_related_fields

        def counted(self, serializer_class=None):
            calls.append(serializer_class)
            return original(self, serializer_class)

        monkeypatch.setattr(UserViewSet, "_infer_serializer_related_fields", counted)
        return calls

    @staticmethod
    def _enable_field_permission(monkeypatch):
        from common.core import serializers as serializers_module
        from common.core.modelset import base as modelset_base

        monkeypatch.setattr(serializers_module, "field_permission_enabled", lambda: True)
        monkeypatch.setattr(modelset_base, "field_permission_enabled", lambda: True)

    @pytest.fixture(autouse=True)
    def _reset_class_cache(self, monkeypatch):
        from common.core.modelset import base as modelset_base

        monkeypatch.setattr(modelset_base, "_RELATED_FIELDS_CACHE", {})

    def test_superuser_requests_reuse_class_cache(self, superuser, monkeypatch):
        calls = self._count_inference(monkeypatch)
        first = self._view(self._request(superuser)).get_serializer_related_fields()
        second = self._view(self._request(superuser)).get_serializer_related_fields()

        assert len(calls) == 1, "同一序列化器类 + 同指纹的推断结果应跨请求复用"
        assert first == second == (["dept"], ["roles", "posts", "rules"])

    def test_cached_result_matches_fresh_inference(self, superuser):
        """复用值与逐请求推断必须同口径：预取面不因缓存而改变。"""
        cached = self._view(self._request(superuser)).get_serializer_related_fields()
        fresh = UserViewSet()
        fresh.action = "list"
        select_fields, prefetch_fields, complete = fresh._infer_serializer_related_fields()
        assert complete is True
        assert cached == (select_fields, prefetch_fields)

    def test_no_request_context_keeps_per_request_inference(self, monkeypatch):
        """无请求上下文（脚本 / 任务 / 离线调用）不写类级缓存。"""
        set_current_request(None)
        calls = self._count_inference(monkeypatch)
        for _ in range(2):
            view = UserViewSet()
            view.action = "list"
            view.get_serializer_related_fields()
        assert len(calls) == 2

    def test_query_fields_subset_reused_and_isolated(self, superuser, monkeypatch):
        """``?fields=`` 子集：同子集复用，不同子集互不串用。"""
        calls = self._count_inference(monkeypatch)
        for _ in range(2):
            self._view(self._request(superuser, {"fields": "pk,username,nickname"})).get_serializer_related_fields()
        assert len(calls) == 1, "同一 ?fields= 子集应复用推断结果"

        narrow = self._view(self._request(superuser, {"fields": "pk"})).get_serializer_related_fields()
        assert len(calls) == 2, "不同 ?fields= 子集不得共用缓存条目"
        assert narrow == ([], []), "子集不含关联字段时不应预取"

    def test_field_whitelist_isolated_and_reused(self, normal_user, monkeypatch):
        """角色字段白名单：不同白名单各推断一次且预取面正确，同白名单命中缓存。"""
        self._enable_field_permission(monkeypatch)
        calls = self._count_inference(monkeypatch)

        narrow = self._view(self._request(normal_user, whitelist=["pk", "username", "nickname"]))
        assert narrow.get_serializer_related_fields() == ([], []), "白名单不含关联字段时不得预取"
        wide = self._view(self._request(normal_user, whitelist=["pk", "username", "dept", "roles", "posts", "rules"]))
        assert wide.get_serializer_related_fields() == (["dept"], ["roles", "posts", "rules"])
        assert len(calls) == 2, "不同白名单各推断一次（不得共用条目）"

        again = self._view(self._request(normal_user, whitelist=["pk", "username", "nickname"]))
        assert again.get_serializer_related_fields() == ([], [])
        assert len(calls) == 2, "同白名单应命中缓存"

    def test_application_grant_isolated(self, superuser, monkeypatch):
        """应用字段级授权穿透超管豁免：不同授权面互不串用，同授权面命中缓存。"""
        calls = self._count_inference(monkeypatch)
        restricted = self._view(self._request(superuser, grant=["pk"]))
        assert restricted.get_serializer_related_fields() == ([], []), "授权只含 pk 时不得预取"

        allowed = self._view(self._request(superuser, grant=["pk", "dept", "roles", "posts", "rules"]))
        assert allowed.get_serializer_related_fields() == (["dept"], ["roles", "posts", "rules"])
        assert len(calls) == 2

        again = self._view(self._request(superuser, grant=["pk"]))
        assert again.get_serializer_related_fields() == ([], [])
        assert len(calls) == 2, "同授权面应命中缓存"

    def test_empty_grant_allowlist_not_confused_with_absent(self, superuser, monkeypatch):
        """「该模型无授权规则 = 不收窄」与「规则为空 = 全拒」必须落在不同缓存条目。"""
        calls = self._count_inference(monkeypatch)
        no_rule = self._view(self._request(superuser))
        assert no_rule.get_serializer_related_fields() == (["dept"], ["roles", "posts", "rules"])
        empty_rule = self._view(self._request(superuser, grant=[]))
        assert empty_rule.get_serializer_related_fields() == ([], [])
        assert len(calls) == 2

    def test_serialized_output_not_affected_by_prefetch_cache(self, normal_user, monkeypatch):
        """越权守护：预取缓存只决定「预取哪些关联」，输出字段面仍按本请求的字段权限裁决。"""
        from identity.serializers.user import UserSerializer

        self._enable_field_permission(monkeypatch)
        # 先让「宽白名单」请求把推断结果写进缓存
        self._view(
            self._request(normal_user, whitelist=["pk", "username", "dept", "roles", "posts", "rules"])
        ).get_serializer_related_fields()

        user = UserInfo.objects.create(username="prefetch_scope_probe", password="x")
        narrow_request = self._request(normal_user, whitelist=["pk", "username"])
        set_current_request(narrow_request)
        payload = UserSerializer(user).to_representation(user)
        assert set(payload) <= {"pk", "username"}, payload


class TestOptimizeQuerysetBehavior:
    def test_auto_prefetch_only_on_configured_actions(self):
        view = UserViewSet()
        view.action = "update"
        result = view.optimize_queryset(UserInfo.objects.all())
        assert not result.query.select_related
        assert not result._prefetch_related_lookups

        view.action = "list"
        result = view.optimize_queryset(UserInfo.objects.all())
        assert result.query.select_related
        # 通用标签：用户列表额外预取标签（TaggedPrefetchMixin，逐行序列化零 N+1）；
        # 标签用 Prefetch + select_related 一轮取回，预取路径名是 tagged_items
        assert _prefetch_names(result) == {"roles", "posts", "rules", "tagged_items"}

    def test_tagged_prefetch_uses_to_attr(self):
        """标签预取挂 ``to_attr``（不是默认预取缓存）。

        ``GenericRelation`` 的默认预取要为每个对象重建一次关联管理器
        （``_apply_rel_filters``）；``to_attr`` 只做一次 setattr，读侧
        （``tags_for_instance``）输出不变。退回默认预取会让这项开销重新出现。
        """
        from django.db.models import Prefetch

        from system.services.tags import TAGS_PREFETCH_ATTR

        view = UserViewSet()
        view.action = "list"
        result = view.optimize_queryset(UserInfo.objects.all())
        tagged = [
            lookup
            for lookup in result._prefetch_related_lookups
            if isinstance(lookup, Prefetch) and lookup.prefetch_through == "tagged_items"
        ]
        assert len(tagged) == 1
        assert tagged[0].to_attr == TAGS_PREFETCH_ATTR

    def test_m2m_prefetch_uses_to_attr(self):
        """自动推断的多对多预取挂 ``to_attr``，读取侧由 ``BaseManyRelatedField`` 对齐。

        默认预取要为每个对象重建关联管理器并绑定结果；``to_attr`` 只做一次 setattr。
        退回默认预取（字符串预取）会让这项逐对象开销重新出现。
        """
        from django.db.models import Prefetch

        from common.core.fields_related import M2M_PREFETCH_ATTR_PREFIX

        view = UserViewSet()
        view.action = "list"
        result = view.optimize_queryset(UserInfo.objects.all())
        m2m = {
            lookup.prefetch_through: lookup
            for lookup in result._prefetch_related_lookups
            if isinstance(lookup, Prefetch) and lookup.prefetch_through in {"roles", "posts", "rules"}
        }
        assert set(m2m) == {"roles", "posts", "rules"}
        for name, lookup in m2m.items():
            assert lookup.to_attr == M2M_PREFETCH_ATTR_PREFIX + name

    def test_m2m_manager_still_usable_after_to_attr_prefetch(self, user_page):
        """``to_attr`` 预取不伪造关联管理器：``obj.<m2m>.all()`` 仍返回同样的行。"""
        view = UserViewSet()
        view.action = "list"
        user = next(iter(view.optimize_queryset(UserInfo.objects.filter(pk=user_page[0].pk))))
        expected = {str(pk) for pk in UserInfo.objects.get(pk=user.pk).roles.values_list("pk", flat=True)}
        assert expected
        assert {str(pk) for pk in user.roles.values_list("pk", flat=True)} == expected

    def test_explicit_nested_prefetch_skips_auto_to_attr(self):
        """显式嵌套预取（``menu__meta`` + ``userrole_set`` 反查绑定角色）优先：不再为同一条关系自动追加 ``to_attr`` 预取。

        两批 Menu 实例互不共享缓存：嵌套预取把 meta 填在默认预取那批上，序列化读的却是
        ``to_attr`` 那批，于是每行 × 每个菜单各查一次菜单元数据，并多一条重复关联查询。
        """
        from django.db.models import Prefetch

        from system.models import DataPermission
        from system.views.admin.permission import DataPermissionViewSet

        view = DataPermissionViewSet()
        view.action = "list"
        result = view.optimize_queryset(DataPermission.objects.all())
        # 列表列包含 roles（反查绑定角色），显式预取同时声明 menu__meta 与 userrole_set
        assert _prefetch_names(result) == {"menu__meta", "userrole_set"}
        assert not [item for item in result._prefetch_related_lookups if isinstance(item, Prefetch)]

    def test_explicit_fields_apply_on_all_actions(self):
        view = LoginLogViewSet()
        view.action = "update"
        view.select_related_fields = ("creator",)
        result = view.optimize_queryset(UserLoginLog.objects.all())
        assert result.query.select_related

    def test_auto_prefetch_disabled_keeps_explicit_fields(self):
        view = UserViewSet()
        view.action = "list"
        view.auto_prefetch_related = False
        view.prefetch_related_fields = ("roles",)
        result = view.optimize_queryset(UserInfo.objects.all())
        assert _prefetch_names(result) == {"roles", "tagged_items"}

    def test_non_queryset_passthrough(self):
        view = UserViewSet()
        view.action = "list"
        assert view.optimize_queryset(["not", "a", "queryset"]) == ["not", "a", "queryset"]


class TestListQueryCount:
    def test_user_list_query_count_and_response(self, auth_client, user_page, monkeypatch):
        # 预热字典缓存（DictChoiceField bind 时读一次；notice_level 还会在 URL 模块
        # 首次导入时被 UserNoticeSerializer 模块级实例化读取），避免读取落入
        # 基线/优化任一窗口造成 16 的差值漂移
        from system.utils.platform.dict import get_dict_items

        get_dict_items("user_gender")
        get_dict_items("notice_level")
        # 预热 PAT 限流速率配置（PatThrottle 全局挂载，首个请求会读一次系统配置）
        # 与 CSP 中间件的两个配置键（所有响应都要读 CSP_MODE / CSP_REPORT_URI，
        # 首次读取会各查一次 systemconfig；不预热会落进基线窗口使差值漂移）
        from common.core.config import SysConfig

        # 逐个读取以预热缓存（值本身不参与断言）
        _ = SysConfig.PAT_RATE_LIMIT, SysConfig.CSP_MODE, SysConfig.CSP_REPORT_URI
        # 再打一次预热请求：序列化层除了上面显式预热的键，还有若干「首次请求才读」的
        # 冷启动查询（字典项等），只靠显式预热覆盖不全，会让它们落进基线窗口造成差值漂移
        # （单独运行该用例时会 +2；跑全量时被其它用例预热掩盖）。本用例只比较「逐行 N+1
        # 差值」，首请求常数开销先预热掉，断言才与运行方式无关
        auth_client.get(USER_URL, {"page": 1, "size": 10})
        monkeypatch.setattr(UserViewSet, "auto_prefetch_related", False)
        with CaptureQueriesContext(connection) as ctx_base:
            resp_base = auth_client.get(USER_URL, {"page": 1, "size": 10})
        monkeypatch.undo()

        with CaptureQueriesContext(connection) as ctx_opt:
            resp_opt = auth_client.get(USER_URL, {"page": 1, "size": 10})

        assert resp_base.status_code == 200
        assert resp_opt.status_code == 200
        # 只比较业务数据：响应外壳的 requestId/timestamp 每次请求必然不同
        assert resp_opt.data["data"] == resp_base.data["data"]

        baseline = len(ctx_base.captured_queries)
        optimized = len(ctx_opt.captured_queries)
        # 页内 6 个用户（含 superuser），每个用户 dept/roles/rules/posts 四个关联字段：
        # 基线 24 条逐行查询，优化后被 3 条 M2M 批量查询替代（dept 走 JOIN），净省 21 条
        assert baseline - optimized == 21

    def test_user_list_business_sql_budget(self, auth_client, user_page):
        """列表热路径 SQL 预算：COUNT / 主查询 / 3 条 M2M 预取 / 1 条标签联表 = 6 条。

        标签预取走 ``Prefetch`` + ``select_related("tag")``（一条 SQL 取回打标关联与标签），
        此前 ``tagged_items__tag`` 是两段式预取、会多一次独立 ``system_tag`` 查询。
        上限守住 6：新增逐行查询或把标签预取退回两段式都会突破。
        """
        auth_client.get(USER_URL, {"page": 1, "size": 10})  # 预热首请求常数开销（配置/字典等）
        with CaptureQueriesContext(connection) as ctx:
            response = auth_client.get(USER_URL, {"page": 1, "size": 10})
        assert response.status_code == 200
        business = [
            query["sql"] for query in ctx.captured_queries if query["sql"].lstrip().upper().startswith("SELECT")
        ]
        assert len(business) <= 6, [sql[:80] for sql in business]
        # 标签随打标关联一轮取回：不得残留独立的 system_tag 查询
        assert not any('FROM "system_tag"' in sql for sql in business)

    def test_login_log_list_query_count_and_response(self, auth_client, user_page, monkeypatch):
        monkeypatch.setattr(LoginLogViewSet, "auto_prefetch_related", False)
        with CaptureQueriesContext(connection) as ctx_base:
            resp_base = auth_client.get(LOGIN_LOG_URL, {"page": 1, "size": 20})
        monkeypatch.undo()

        with CaptureQueriesContext(connection) as ctx_opt:
            resp_opt = auth_client.get(LOGIN_LOG_URL, {"page": 1, "size": 20})

        assert resp_base.status_code == 200
        assert resp_opt.status_code == 200
        assert resp_opt.data["data"] == resp_base.data["data"]

        baseline = len(ctx_base.captured_queries)
        optimized = len(ctx_opt.captured_queries)
        # 页内 6 条日志，每条基线多一次 creator 查询
        assert baseline - optimized >= 6
