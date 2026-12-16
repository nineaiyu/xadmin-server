# -*- coding: utf-8 -*-
"""个人访问令牌（PAT）：创建一次明文 + 哈希存储 + 认证链 + 吊销即时失效 + 清理。"""

import datetime
import json

import pytest
from django.core.cache import cache as django_cache
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from audit.models import OperationLog
from common.core.auth import PersonalAccessTokenAuthentication, path_allowed_by_scopes
from common.core.config import SysConfig
from common.core.permission import IsAuthenticated as ApiIsAuthenticated
from common.core.permission import PatScopePermission
from common.core.response import ApiResponse
from common.core.throttle import PatThrottle
from identity.models.token import PersonalAccessToken
from identity.views.user.token import PersonalAccessTokenViewSet
from system.models import Menu
from system.tasks import auto_clean_pat_job

pytestmark = pytest.mark.django_db

TOKENS_URL = "/api/identity/personal-access-tokens"


def _create_token(user, name="ci-token", **kwargs):
    # 序列化器契约：空 scopes 需显式确认「不限」；本文件既有用例默认创建全量
    # 凭证，统一由 helper 注入确认位（空 scope 校验语义由专项用例守护）
    if "scopes" not in kwargs and "unrestricted" not in kwargs:
        kwargs["unrestricted"] = True
    factory = APIRequestFactory()
    request = factory.post(TOKENS_URL, {"name": name, **kwargs}, format="json")
    force_authenticate(request, user=user)
    return PersonalAccessTokenViewSet.as_view({"post": "create"})(request)


def _auth_request(token, user=None):
    factory = APIRequestFactory()
    request = factory.get(TOKENS_URL, HTTP_AUTHORIZATION=f"Pat {token}")
    return PersonalAccessTokenAuthentication().authenticate(request)


def test_create_returns_plain_token_once_and_stores_hash(superuser):
    """创建返回明文一次；库内只有哈希与前缀；重复创建得到不同凭证。"""
    response = _create_token(superuser)
    assert response.data["code"] == 1000
    data = response.data["data"]
    plain = data["token"]
    assert plain.startswith("pat_")
    assert len(plain) > 40
    record = PersonalAccessToken.objects.get(pk=data["pk"])
    assert record.token_hash != plain  # 库内是哈希
    assert len(record.token_hash) == 64
    assert record.token_prefix == plain[:12]
    assert record.creator == superuser
    assert record.is_active is True
    # 详情/列表不再返回明文
    instance = PersonalAccessToken.objects.get(pk=data["pk"])
    serializer = PersonalAccessTokenViewSet.serializer_class(instance)
    assert serializer.data["token"] is None

    response2 = _create_token(superuser, name="second")
    assert response2.data["data"]["token"] != plain


def test_pat_authenticates_and_sets_user(superuser):
    """有效凭证认证通过并挂载所属用户。"""
    response = _create_token(superuser)
    plain = response.data["data"]["token"]
    user, token_obj = _auth_request(plain)
    assert user.pk == superuser.pk
    assert token_obj.token_prefix == plain[:12]


def test_pat_last_used_time_throttled(superuser):
    """last_used_time 经 60s 节流：连续认证只回写一次。"""
    response = _create_token(superuser)
    plain = response.data["data"]["token"]
    _auth_request(plain)
    record = PersonalAccessToken.objects.get(token_prefix=plain[:12])
    first_used = record.last_used_time
    assert first_used is not None
    # 节流窗口内第二次认证不回写（last_used_time 不变）
    import time

    time.sleep(0.01)
    _auth_request(plain)
    record.refresh_from_db()
    assert record.last_used_time == first_used


def test_pat_invalid_or_revoked_fails_closed(superuser):
    """无效凭证/停用/过期/伪造：显式 401（fail-closed），无 Pat 头静默跳过。"""
    response = _create_token(superuser)
    plain = response.data["data"]["token"]
    record = PersonalAccessToken.objects.get(pk=response.data["data"]["pk"])

    # 停用即吊销（无需缓存失效链路）
    record.is_active = False
    record.save(update_fields=["is_active", "updated_time"])
    with pytest.raises(AuthenticationFailed):
        _auth_request(plain)

    # 重新启用后过期时间生效
    record.is_active = True
    record.expired_at = timezone.now() - datetime.timedelta(seconds=1)
    record.save(update_fields=["is_active", "expired_at", "updated_time"])
    with pytest.raises(AuthenticationFailed):
        _auth_request(plain)

    # 伪造凭证
    with pytest.raises(AuthenticationFailed):
        _auth_request("pat_totally-forged-token-value")

    # 无 Pat 头：静默返回 None，不干扰 JWT 认证链
    from rest_framework.test import APIRequestFactory

    request = APIRequestFactory().get(TOKENS_URL)
    assert PersonalAccessTokenAuthentication().authenticate(request) is None


def test_pat_queryset_scoped_to_creator(superuser, normal_user):
    """取值域严格个人：含超管在内只见本人凭证。"""
    mine = _create_token(superuser)
    _create_token(normal_user)

    from rest_framework.test import APIRequestFactory, force_authenticate

    factory = APIRequestFactory()
    request = factory.get(TOKENS_URL)
    force_authenticate(request, user=superuser)
    response = PersonalAccessTokenViewSet.as_view({"get": "list"})(request)
    pks = (
        [item["pk"] for item in response.data["data"]["results"]]
        if isinstance(response.data["data"], dict)
        else [item["pk"] for item in response.data["data"]]
    )
    assert str(mine.data["data"]["pk"]) in [str(pk) for pk in pks]
    assert len(pks) == 1


def test_pat_list_search_filters(superuser, normal_user):
    """列表过滤：名称/前缀模糊 + 启用状态精确；个人取值域不因过滤后端放宽。"""
    mine = _create_token(superuser, name="alpha-token")
    other = _create_token(normal_user, name="alpha-other")
    mine_pk = str(mine.data["data"]["pk"])
    other_pk = str(other.data["data"]["pk"])

    def _list_pks(query):
        factory = APIRequestFactory()
        request = factory.get(TOKENS_URL, query)
        force_authenticate(request, user=superuser)
        response = PersonalAccessTokenViewSet.as_view({"get": "list"})(request)
        data = response.data["data"]
        results = data["results"] if isinstance(data, dict) else data
        return [str(item["pk"]) for item in results]

    # 模糊命中本人凭证，且他人同名凭证不出现在本人列表（个人取值域不被过滤放宽）
    pks = _list_pks({"name": "alpha"})
    assert mine_pk in pks
    assert other_pk not in pks

    assert _list_pks({"name": "no-such-token"}) == []
    assert _list_pks({"token_prefix": mine.data["data"]["token_prefix"]}) == [mine_pk]
    assert _list_pks({"is_active": "false"}) == []


def test_pat_request_hits_api_and_revocation_blocks(superuser):
    """端到端：Pat 头调接口 200 → 吊销后 401。"""
    response = _create_token(superuser)
    plain = response.data["data"]["token"]
    record = PersonalAccessToken.objects.get(pk=response.data["data"]["pk"])

    from rest_framework.test import APIRequestFactory

    factory = APIRequestFactory()
    request = factory.get(TOKENS_URL, HTTP_AUTHORIZATION=f"Pat {plain}")
    # 显式走认证类装配（white URL + 认证链在 RequestFactory 单元测试里需手动触发）
    from common.core.auth import PersonalAccessTokenAuthentication

    user, _ = PersonalAccessTokenAuthentication().authenticate(request)
    assert user.pk == superuser.pk

    record.is_active = False
    record.save(update_fields=["is_active", "updated_time"])
    request = factory.get(TOKENS_URL, HTTP_AUTHORIZATION=f"Pat {plain}")
    from rest_framework.exceptions import AuthenticationFailed

    with pytest.raises(AuthenticationFailed):
        PersonalAccessTokenAuthentication().authenticate(request)


def test_auto_clean_pat_removes_expired_and_inactive(superuser):
    """清理：过期超 30 天的凭证，以及停用且 30 天未更新的凭证。"""
    expired_long_ago = PersonalAccessToken.objects.create(
        creator=superuser,
        name="expired",
        token_hash="a" * 64,
        token_prefix="pat_expired1",
        expired_at=timezone.now() - datetime.timedelta(days=31),
    )
    inactive_stale = PersonalAccessToken.objects.create(
        creator=superuser,
        name="inactive",
        token_hash="b" * 64,
        token_prefix="pat_inactive",
        is_active=False,
    )
    PersonalAccessToken.objects.filter(pk=inactive_stale.pk).update(
        updated_time=timezone.now() - datetime.timedelta(days=31)
    )
    keep_active = PersonalAccessToken.objects.create(
        creator=superuser, name="active", token_hash="c" * 64, token_prefix="pat_active"
    )
    keep_expired_recent = PersonalAccessToken.objects.create(
        creator=superuser,
        name="recent",
        token_hash="d" * 64,
        token_prefix="pat_recent",
        expired_at=timezone.now() - datetime.timedelta(days=2),
    )

    removed = auto_clean_pat_job.run()
    assert removed == 2
    assert not PersonalAccessToken.objects.filter(pk__in=[expired_long_ago.pk, inactive_stale.pk]).exists()
    assert PersonalAccessToken.objects.filter(pk__in=[keep_active.pk, keep_expired_recent.pk]).exists()


def test_pat_owner_user_inactive_rejected(superuser):
    """所属用户被停用后凭证拒绝（防停用账号借道 PAT 继续访问）。"""
    response = _create_token(superuser)
    plain = response.data["data"]["token"]
    superuser.is_active = False
    superuser.save(update_fields=["is_active"])
    with pytest.raises(AuthenticationFailed):
        _auth_request(plain)


# ---------------------------------------------------------------------------
# scope 与调用审计 / 限流
# ---------------------------------------------------------------------------


class _ScopeProbeView(APIView):
    """scope 校验探针：真实走认证 + 权限链（限流关闭单独测）。"""

    authentication_classes = [PersonalAccessTokenAuthentication]
    permission_classes = [ApiIsAuthenticated, PatScopePermission]
    throttle_classes = []

    def get(self, request, *args, **kwargs):
        return ApiResponse(data={"ok": True})


class _ScopeDefaultChainProbeView(APIView):
    """只挂 IsAuthenticated 的探针：模拟 action 级 permission_classes 覆写掉默认链。"""

    authentication_classes = [PersonalAccessTokenAuthentication]
    permission_classes = [ApiIsAuthenticated]
    throttle_classes = []

    def get(self, request, *args, **kwargs):
        return ApiResponse(data={"ok": True})


def _probe(plain_token, path, view_cls=_ScopeProbeView):
    request = APIRequestFactory().get(path, HTTP_AUTHORIZATION=f"Pat {plain_token}")
    # DRF 异常处理器会 set_rollback：包独立 atomic 块，保持外层测试事务可用
    with transaction.atomic():
        return view_cls.as_view()(request)


@pytest.fixture(autouse=True)
def _restore_pat_rate_limit():
    """限流速率配置与节流历史按用例隔离，防止污染其他用例。"""
    yield
    SysConfig.set_value("PAT_RATE_LIMIT", "60/min")
    django_cache.clear()


class _MethodProbeView(APIView):
    """方法维度 scope 探针：同一路径 GET / POST 均可用。"""

    authentication_classes = [PersonalAccessTokenAuthentication]
    permission_classes = [ApiIsAuthenticated]
    throttle_classes = []

    def get(self, request, *args, **kwargs):
        return ApiResponse(data={"ok": True})

    def post(self, request, *args, **kwargs):
        return ApiResponse(data={"ok": True})


def test_scope_method_prefix_semantics_pure_function():
    """``METHOD /path`` 条目：只放行该方法的该路径；纯路径条目不受方法影响。"""
    scopes = ["GET /api/identity/user", "/api/identity/role"]
    assert path_allowed_by_scopes("/api/identity/user", scopes, "GET") is True
    assert path_allowed_by_scopes("/api/identity/user", scopes, "get") is True
    assert path_allowed_by_scopes("/api/identity/user", scopes, "POST") is False
    # 无方法前缀的条目不限方法
    assert path_allowed_by_scopes("/api/identity/role", scopes, "POST") is True
    # 请求方法未知时，方法限定条目不匹配（fail-closed）
    assert path_allowed_by_scopes("/api/identity/user", ["GET /api/identity/user"]) is False


def test_scope_method_prefix_enforced_in_request(superuser):
    """真实请求：``GET /api/identity/user`` 放行 GET、拦住 POST。"""
    plain = _create_token(superuser, scopes=["GET /api/identity/user"]).data["data"]["token"]
    assert _probe(plain, "/api/identity/user", _MethodProbeView).status_code == 200
    request = APIRequestFactory().post("/api/identity/user", HTTP_AUTHORIZATION=f"Pat {plain}")
    with transaction.atomic():
        response = _MethodProbeView.as_view()(request)
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_ip_allowed_by_allowlist_pure_function():
    """IP 白名单：空 = 不限；单 IP/CIDR 命中；非法条目跳过；客户端 IP 不可解析即拒绝。"""
    from common.core.auth import ip_allowed_by_allowlist

    assert ip_allowed_by_allowlist("127.0.0.1", []) is True
    assert ip_allowed_by_allowlist("127.0.0.1", ["127.0.0.1"]) is True
    assert ip_allowed_by_allowlist("127.0.0.2", ["127.0.0.1"]) is False
    assert ip_allowed_by_allowlist("10.1.2.3", ["10.0.0.0/8"]) is True
    assert ip_allowed_by_allowlist("192.168.1.1", ["10.0.0.0/8"]) is False
    # 非法条目跳过，其余条目照常生效
    assert ip_allowed_by_allowlist("127.0.0.1", ["not-an-ip", "127.0.0.1"]) is True
    assert ip_allowed_by_allowlist("127.0.0.1", ["not-an-ip"]) is False
    # 客户端 IP 不可解析（如 get_request_ip 兜底的 unknown）：fail-closed
    assert ip_allowed_by_allowlist("unknown", ["127.0.0.1"]) is False


def test_pat_ip_allowlist_blocks_authentication(superuser):
    """白名单未命中的凭证：认证阶段即拒绝（探针视图走真实认证链）。

    DRF 对无 WWW-Authenticate 挑战的认证失败统一返回 403（与 scope 越界同码）。
    """
    blocked = _create_token(superuser, ip_allowlist=["10.0.0.1"]).data["data"]["token"]
    request = APIRequestFactory().get("/api/identity/user", HTTP_AUTHORIZATION=f"Pat {blocked}")
    with transaction.atomic():
        response = _ScopeProbeView.as_view()(request)
    assert response.status_code == status.HTTP_403_FORBIDDEN

    allowed = _create_token(superuser, name="allowed", ip_allowlist=["127.0.0.1"]).data["data"]["token"]
    assert _probe(allowed, "/api/identity/user").status_code == 200


def test_ip_allowlist_crud_cleaning_via_api(superuser):
    """IP 白名单编辑：去空白/去重/丢弃空串；非法格式被拒；None = 不限。"""
    pk = _create_token(superuser).data["data"]["pk"]

    def _patch(payload):
        request = APIRequestFactory().patch(f"{TOKENS_URL}/{pk}", payload, format="json")
        force_authenticate(request, user=superuser)
        with transaction.atomic():
            return PersonalAccessTokenViewSet.as_view({"patch": "partial_update"})(request, pk=pk)

    response = _patch({"ip_allowlist": [" 127.0.0.1 ", "127.0.0.1", "", "10.0.0.0/8"]})
    assert response.data["code"] == 1000
    assert response.data["data"]["ip_allowlist"] == ["127.0.0.1", "10.0.0.0/8"]

    invalid = _patch({"ip_allowlist": ["127.0.0.1", "999.1.1.1"]})
    assert invalid.status_code == status.HTTP_400_BAD_REQUEST
    assert "999.1.1.1" in json.dumps(invalid.data, ensure_ascii=False)

    assert _patch({"ip_allowlist": None}).data["data"]["ip_allowlist"] == []


def test_path_allowed_by_scopes_pure_function():
    """纯函数口径：空清单放行；前缀/正则命中；非法正则跳过不 500。"""
    assert path_allowed_by_scopes("/api/identity/user/1", []) is True
    assert path_allowed_by_scopes("/api/identity/user/1", ["/api/identity/user"]) is True
    assert path_allowed_by_scopes("/api/identity/role", ["/api/identity/user"]) is False
    assert path_allowed_by_scopes("/api/identity/role", [r"/api/identity/role$"]) is True
    # 非法正则被跳过：不匹配该条，但清单内其余条目照常生效
    assert path_allowed_by_scopes("/api/identity/user", ["[invalid", "/api/identity/user"]) is True
    assert path_allowed_by_scopes("/api/identity/role", ["[invalid"]) is False
    # 锚定后整串匹配：`$` 不允许尾部换行绕过（search 语义会放行）
    assert path_allowed_by_scopes("/api/identity/user\n", [r"^/api/identity/user$"]) is False


def test_scope_empty_allows_all_paths(superuser):
    """旧 token（无 scopes）行为不变：任意路径放行。"""
    plain = _create_token(superuser).data["data"]["token"]
    for path in ("/api/identity/user", "/api/identity/role", "/api/settings/basic"):
        assert _probe(plain, path).status_code == 200


def test_scope_prefix_allows_hit_and_blocks_out_of_scope(superuser):
    """scope 前缀命中放行、越界 403（scope 不做数据权限收窄，登记边界）。"""
    plain = _create_token(superuser, scopes=["/api/identity/user"]).data["data"]["token"]
    assert _probe(plain, "/api/identity/user").status_code == 200
    assert _probe(plain, "/api/identity/user/1").status_code == 200
    assert _probe(plain, "/api/identity/role").status_code == status.HTTP_403_FORBIDDEN


def test_scope_enforced_when_permission_classes_overridden(superuser):
    """显式覆写 permission_classes（只挂 IsAuthenticated）时 scope 仍生效。

    回归守护：DRF 的 action 级 permission_classes 会整体替换默认链，若 scope 校验
    写成独立权限类就会被漏掉（改密/解绑 MFA/重置 MFA 等入口正是这种写法）。
    """
    plain = _create_token(superuser, scopes=["/api/identity/user"]).data["data"]["token"]
    assert _probe(plain, "/api/identity/user", _ScopeDefaultChainProbeView).status_code == 200
    assert _probe(plain, "/api/identity/role", _ScopeDefaultChainProbeView).status_code == status.HTTP_403_FORBIDDEN


def test_scope_invalid_regex_not_500(superuser):
    """库内既有非法正则条目：运行期跳过该条不 500，其余条目照常生效。

    写入侧已改为直接拒绝（见 ``TestScopeAnchoring::test_invalid_scope_regex_rejected_on_write``），
    此处守护历史库数据（绕过序列化器直写）的运行期容忍度。
    """
    from common.core.auth import hash_pat_token

    plain = "pat_legacy-invalid-regex"
    PersonalAccessToken.objects.create(
        name="legacy-invalid",
        token_hash=hash_pat_token(plain),
        token_prefix=plain[:12],
        scopes=["[invalid", "/api/identity/user"],
        creator=superuser,
    )
    assert _probe(plain, "/api/identity/user").status_code == 200
    assert _probe(plain, "/api/identity/role").status_code == status.HTTP_403_FORBIDDEN


def test_dual_header_jwt_plus_pat_scope_still_enforced(superuser):
    """同请求带 JWT + Pat 双 header：JWT 认证胜出（pat_scopes 未挂），scope 仍生效
    （PatScopePermission 从原始头补解析凭证，评审复盘）。"""
    plain = _create_token(superuser, scopes=["/api/identity/user"]).data["data"]["token"]
    request = APIRequestFactory().get("/api/identity/role", HTTP_AUTHORIZATION=f"Pat {plain}")
    force_authenticate(request, user=superuser)  # 模拟 JWT 胜出：user 直挂、认证类不触发
    with transaction.atomic():
        response = _ScopeProbeView.as_view()(request)
    assert response.status_code == status.HTTP_403_FORBIDDEN

    request = APIRequestFactory().get("/api/identity/user", HTTP_AUTHORIZATION=f"Pat {plain}")
    force_authenticate(request, user=superuser)
    assert _ScopeProbeView.as_view()(request).status_code == 200


def test_dual_header_pat_scope_lookup_cached_by_hash(superuser, django_assert_num_queries):
    """双 header 兜底路径的凭证查询按 token 哈希短缓存：第二次解析零查库、结果一致。"""
    from common.core.permission import resolve_pat_scopes

    plain = _create_token(superuser, scopes=["/api/identity/user"]).data["data"]["token"]
    expected = PersonalAccessToken.objects.get(token_prefix=plain[:12]).scopes

    def _resolve():
        request = APIRequestFactory().get("/api/identity/user", HTTP_AUTHORIZATION=f"Pat {plain}")
        return resolve_pat_scopes(request)

    with django_assert_num_queries(1):
        assert _resolve() == expected
    with django_assert_num_queries(0):
        assert _resolve() == expected


class _ThrottleProbeView(APIView):
    authentication_classes = [PersonalAccessTokenAuthentication]
    permission_classes = [ApiIsAuthenticated]
    throttle_classes = [PatThrottle]

    def get(self, request, *args, **kwargs):
        return ApiResponse(data={"ok": True})


def test_pat_throttle_limit_and_unlimited(superuser):
    """限流阈值生效（超额 429）；0 = 不限；非 PAT 请求不受影响。"""
    plain = _create_token(superuser).data["data"]["token"]

    def _hit():
        request = APIRequestFactory().get("/api/identity/user", HTTP_AUTHORIZATION=f"Pat {plain}")
        return _ThrottleProbeView.as_view()(request)

    SysConfig.set_value("PAT_RATE_LIMIT", "2/min")
    django_cache.clear()
    assert _hit().status_code == 200
    assert _hit().status_code == 200
    with transaction.atomic():
        response = _hit()
    assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS

    # 0 = 不限（清空节流历史后验证）
    SysConfig.set_value("PAT_RATE_LIMIT", "0")
    django_cache.clear()
    for _ in range(4):
        assert _hit().status_code == 200

    # 限流按凭证隔离：换凭证不受上一凭证历史影响（token_hash 独立 key）
    SysConfig.set_value("PAT_RATE_LIMIT", "1/min")
    django_cache.clear()
    plain2 = _create_token(superuser, name="second").data["data"]["token"]
    request = APIRequestFactory().get("/api/identity/user", HTTP_AUTHORIZATION=f"Pat {plain2}")
    assert _ThrottleProbeView.as_view()(request).status_code == 200

    # 非 PAT 请求（JWT 会话）不经过 PAT 限流
    django_cache.clear()
    request = APIRequestFactory().get("/api/identity/user")
    force_authenticate(request, user=superuser)
    assert _ThrottleProbeView.as_view()(request).status_code == 200


def test_scopes_crud_cleaning_via_api(superuser):
    """scope 编辑：清洗空白/去重/丢弃空串/逐条锚定；None = 不限。"""
    response = _create_token(superuser)
    pk = response.data["data"]["pk"]

    factory = APIRequestFactory()
    request = factory.patch(
        f"{TOKENS_URL}/{pk}",
        {"scopes": [" /api/identity/user ", "/api/identity/user", "", "/api/identity/role"]},
        format="json",
    )
    force_authenticate(request, user=superuser)
    response = PersonalAccessTokenViewSet.as_view({"patch": "partial_update"})(request, pk=pk)
    assert response.data["code"] == 1000
    assert response.data["data"]["scopes"] == [
        "^(?:/api/identity/user)(/.*)?$",
        "^(?:/api/identity/role)(/.*)?$",
    ]

    request = APIRequestFactory().patch(f"{TOKENS_URL}/{pk}", {"scopes": None, "unrestricted": True}, format="json")
    force_authenticate(request, user=superuser)
    response = PersonalAccessTokenViewSet.as_view({"patch": "partial_update"})(request, pk=pk)
    assert response.data["data"]["scopes"] == []


class TestUnrestrictedConfirmation:
    """空 scope 创建/更新契约：未显式确认「不限」→ 400；确认后放行；存量不回溯。"""

    def test_create_empty_scopes_without_confirmation_rejected(self, superuser):
        """创建时不传 scopes 且不确认 → 400，字段错误挂在 scopes 上，不落库。"""
        request = APIRequestFactory().post(TOKENS_URL, {"name": "no-scope"}, format="json")
        force_authenticate(request, user=superuser)
        with transaction.atomic():
            response = PersonalAccessTokenViewSet.as_view({"post": "create"})(request)
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "scopes" in response.data
        assert not PersonalAccessToken.objects.filter(name="no-scope").exists()

    def test_create_empty_scopes_with_confirmation_allowed(self, superuser):
        """显式 unrestricted=true：空 scope（=不限范围）放行。"""
        response = _create_token(superuser, name="confirmed")
        assert response.data["code"] == 1000
        record = PersonalAccessToken.objects.get(pk=response.data["data"]["pk"])
        assert record.scopes == []
        # 存量空 scope 凭证运行期语义不变：任意路径放行（空=不限）
        plain = response.data["data"]["token"]
        assert _probe(plain, "/api/identity/user").status_code == 200

    def test_create_with_scopes_needs_no_confirmation(self, superuser):
        """带 scope 创建：无需确认位（受限范围本来就不是「不限」）。"""
        response = _create_token(superuser, name="scoped", scopes=["/api/identity/user"])
        assert response.data["code"] == 1000

    def test_update_clearing_scopes_requires_confirmation(self, superuser):
        """更新把范围清空：同样需要确认，未确认 → 400。"""
        pk = _create_token(superuser, name="clear-scope", scopes=["/api/identity/user"]).data["data"]["pk"]

        request = APIRequestFactory().patch(f"{TOKENS_URL}/{pk}", {"scopes": []}, format="json")
        force_authenticate(request, user=superuser)
        with transaction.atomic():
            response = PersonalAccessTokenViewSet.as_view({"patch": "partial_update"})(request, pk=pk)
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "scopes" in response.data

        request = APIRequestFactory().patch(f"{TOKENS_URL}/{pk}", {"scopes": [], "unrestricted": True}, format="json")
        force_authenticate(request, user=superuser)
        with transaction.atomic():
            response = PersonalAccessTokenViewSet.as_view({"patch": "partial_update"})(request, pk=pk)
        assert response.data["code"] == 1000
        assert response.data["data"]["scopes"] == []

    def test_update_not_touching_scopes_skips_check(self, superuser):
        """存量空 scope 凭证只改吊销/续期：不回溯校验（运行期语义不受影响）。"""
        from common.core.auth import hash_pat_token

        plain = "pat_legacy-empty-scopes"
        record = PersonalAccessToken.objects.create(
            name="legacy",
            token_hash=hash_pat_token(plain),
            token_prefix=plain[:12],
            scopes=[],
            creator=superuser,
        )
        request = APIRequestFactory().patch(f"{TOKENS_URL}/{record.pk}", {"is_active": False}, format="json")
        force_authenticate(request, user=superuser)
        with transaction.atomic():
            response = PersonalAccessTokenViewSet.as_view({"patch": "partial_update"})(request, pk=record.pk)
        assert response.data["code"] == 1000
        assert response.data["data"]["is_active"] is False


class TestScopeAnchoring:
    """scope 条目锚定收口：手写 ``api/identity/user`` 不再粘连命中 ``/api/identity/user-logs``。"""

    def test_normalize_scope_entry_forms(self):
        """规范化形态：前缀语义 / 精确语义 / 方法前缀 / 已锚定原样 / 非法拒绝。"""
        from common.core.auth import normalize_scope_entry

        assert normalize_scope_entry("api/identity/user") == "^(?:/api/identity/user)(/.*)?$"
        assert normalize_scope_entry("GET api/identity/user") == "GET ^(?:/api/identity/user)(/.*)?$"
        assert normalize_scope_entry(" /api/identity/user/ ") == "^(?:/api/identity/user)(/.*)?$"
        # 尾 $ = 精确语义（仅该地址本身）
        assert normalize_scope_entry("api/identity/user$") == "^(?:/api/identity/user)$"
        # 已完整锚定（权限点勾选生成形态）：原样保留
        assert normalize_scope_entry("GET ^/api/identity/user/?$") == "GET ^/api/identity/user/?$"
        assert normalize_scope_entry("") == ""
        assert normalize_scope_entry("   ") == ""
        with pytest.raises(ValueError):
            normalize_scope_entry("[invalid")

    def test_scope_display_value_readable_forms(self):
        """展示形态还原（仅展示层，判定语义不变）。"""
        from identity.utils.pat_scope import scope_display_value

        assert scope_display_value("GET ^/api/identity/user/?$") == "GET /api/identity/user"
        assert scope_display_value("^(?:/api/identity/user)(/.*)?$") == "/api/identity/user"
        assert scope_display_value("^(?:/api/identity/user)$") == "/api/identity/user"
        assert scope_display_value("") == ""
        # 自定义正则原样返回（不过度猜测）
        assert scope_display_value(r"^/api/identity/user/[^/]+/?$") == "/api/identity/user/[^/]+"

    def test_saved_entry_is_anchored_and_blocks_glued_prefix(self, superuser):
        """保存即锚定：库内条目为锚定形态，粘连地址（-logs）与相似前缀被 403。"""
        plain = _create_token(superuser, scopes=["api/identity/user"]).data["data"]["token"]
        record = PersonalAccessToken.objects.get(token_prefix=plain[:12])
        assert record.scopes == ["^(?:/api/identity/user)(/.*)?$"]

        assert _probe(plain, "/api/identity/user").status_code == 200
        assert _probe(plain, "/api/identity/user/1").status_code == 200
        assert _probe(plain, "/api/identity/user-logs").status_code == status.HTTP_403_FORBIDDEN
        assert _probe(plain, "/api/identity/role").status_code == status.HTTP_403_FORBIDDEN

    def test_runtime_anchoring_covers_legacy_rows(self, superuser):
        """历史库中的非锚定条目运行期同样锚定（不改库也收口，防上线前存量漏改）。"""
        from common.core.auth import hash_pat_token

        plain = "pat_legacy-unanchored-entry"
        PersonalAccessToken.objects.create(
            name="legacy",
            token_hash=hash_pat_token(plain),
            token_prefix=plain[:12],
            scopes=["api/identity/user"],
            creator=superuser,
        )
        assert _probe(plain, "/api/identity/user/1").status_code == 200
        assert _probe(plain, "/api/identity/user-logs").status_code == status.HTTP_403_FORBIDDEN

    def test_invalid_scope_regex_rejected_on_write(self, superuser):
        """非法正则条目写入即 400（不再静默跳过）。"""
        request = APIRequestFactory().post(TOKENS_URL, {"name": "bad-scope", "scopes": ["[invalid"]}, format="json")
        force_authenticate(request, user=superuser)
        # DRF 异常处理器会 set_rollback：包独立 atomic 块，保持外层测试事务可用
        with transaction.atomic():
            response = PersonalAccessTokenViewSet.as_view({"post": "create"})(request)
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "[invalid" in json.dumps(response.data, ensure_ascii=False)
        assert not PersonalAccessToken.objects.filter(name="bad-scope").exists()

    def test_application_scopes_anchored_on_write(self, superuser):
        """开放平台应用 scope 同口径锚定（应用 scope 会作为 OAuth 访问凭证下发）。"""
        from open_platform.views.open.open import ApiApplicationViewSet
        from rest_framework.test import APIRequestFactory, force_authenticate

        from identity.models.token import ApiApplication

        request = APIRequestFactory().post(
            "/api/identity/api-applications",
            {"name": "锚定应用", "scopes": ["api/identity/user"], "rate_limit_per_minute": 0},
            format="json",
        )
        force_authenticate(request, user=superuser)
        response = ApiApplicationViewSet.as_view({"post": "create"})(request)
        assert response.data["code"] == 1000, response.data

        record = ApiApplication.objects.get(pk=response.data["data"]["pk"])
        assert record.scopes == ["^(?:/api/identity/user)(/.*)?$"]


class TestScopeOptions:
    """接口范围选项：`scope-options` 只列本人有权限的接口，且条目与 scope 判定自洽。

    用户此前只能手填路径/正则（不知道写什么），选项接口把「我有权限的接口」直接
    列出来勾选；条目为锚定正则，钉住「只放行勾选的那一个接口」。
    """

    @staticmethod
    def _call(user):
        request = APIRequestFactory().get(f"{TOKENS_URL}/scope-options")
        force_authenticate(request, user=user)
        return PersonalAccessTokenViewSet.as_view({"get": "scope_options"})(request)

    @staticmethod
    def _values(data):
        return [option["value"] for group in data["groups"] for option in group["options"]]

    def test_superuser_lists_enabled_permission_menus(self, superuser, menu_factory):
        """超管：全部启用的权限菜单（`IsAuthenticated` 对超管放行，不受角色有无影响）。"""
        menu_factory("list:SystemUser", path="api/identity/user$", method="GET")
        menu_factory("list:SystemRole", path="api/identity/role$", method="GET")
        menu_factory("list:Disabled", path="api/system/disabled$", method="GET", is_active=False)

        response = self._call(superuser)
        assert response.data["code"] == 1000
        data = response.data["data"]
        values = self._values(data)
        assert "GET ^/api/identity/user/?$" in values
        assert "GET ^/api/identity/role/?$" in values
        # 停用菜单不属于可授权范围
        assert "GET ^/api/system/disabled/?$" not in values
        assert data["total"] == len(values)

    def test_normal_user_only_sees_granted_menus(self, normal_user, role, menu_factory):
        """普通用户：只有角色绑定的菜单出现，未授权接口不提供选项。"""
        granted = menu_factory("list:SystemUser", path="api/identity/user$", method="GET")
        menu_factory("list:SystemRole", path="api/identity/role$", method="GET")
        role.menu.add(granted)
        django_cache.clear()  # 权限缓存 24h：授权变更后需失效再取

        data = self._call(normal_user).data["data"]
        assert self._values(data) == ["GET ^/api/identity/user/?$"]

    def test_scope_entry_is_anchored_to_single_api(self, superuser, menu_factory):
        """条目锚定到单个接口：详情条目不放行列表/子路径/相似前缀，且限定方法。"""
        menu_factory(
            "retrieve:SystemUser",
            path="api/identity/user/(?P<pk>[^/.]+)$",
            method="GET",
        )
        entry = self._values(self._call(superuser).data["data"])[0]
        assert entry == "GET ^/api/identity/user/[^/]+/?$"
        assert path_allowed_by_scopes("/api/identity/user/1", [entry], "GET") is True
        assert path_allowed_by_scopes("/api/identity/user", [entry], "GET") is False
        assert path_allowed_by_scopes("/api/identity/user/1/cancel", [entry], "GET") is False
        assert path_allowed_by_scopes("/api/identity/user-center/1", [entry], "GET") is False
        assert path_allowed_by_scopes("/api/identity/user/1", [entry], "POST") is False

    def test_scope_option_display_fields(self, superuser, menu_factory):
        """展示字段：占位符转 ``{pk}``、标题去录入标记、分组沿用父菜单标题。"""
        parent = menu_factory("menus.userManagement", path="user/index", menu_type=Menu.MenuChoices.MENU)
        child = menu_factory(
            "retrieve:SystemUser",
            path="api/identity/user/(?P<pk>[^/.]+)$",
            method="GET",
            parent=parent,
        )
        child.meta.title = "U-获取用户的详情"
        child.meta.save(update_fields=["title"])

        data = self._call(superuser).data["data"]
        group = data["groups"][0]
        assert group["title"] == "menus.userManagement"  # i18n key 原样下发，前端 te 翻译
        option = group["options"][0]
        assert option["method"] == "GET"
        assert option["path"] == "/api/identity/user/{pk}"
        assert option["label"] == "获取用户的详情"
        assert option["code"] == "retrieve:SystemUser"

    def test_scope_option_entry_enforced_in_request(self, superuser, menu_factory):
        """勾选项落到凭证上即生效：放行该接口、拦住未勾选的兄弟接口。"""
        menu_factory("list:SystemUser", path="api/identity/user$", method="GET")
        menu_factory("list:SystemRole", path="api/identity/role$", method="GET")
        entry = "GET ^/api/identity/user/?$"
        assert entry in self._values(self._call(superuser).data["data"])

        plain = _create_token(superuser, scopes=[entry]).data["data"]["token"]
        assert _probe(plain, "/api/identity/user").status_code == 200
        with transaction.atomic():
            response = _probe(plain, "/api/identity/role")
        assert response.status_code == status.HTTP_403_FORBIDDEN


def _create_operation_log(user, path="/api/identity/user", status_code=1000, token_pk=None):
    return OperationLog.objects.create(
        creator=user,
        module="Probe",
        path=path,
        method="GET",
        status_code=status_code,
        token_pk=token_pk,
        auth_type=OperationLog.AuthType.PAT if token_pk else None,
    )


def test_operation_log_keeps_token_pk_after_token_deleted(superuser):
    """凭证删除后审计不断链：日志仍持有 token_pk 且可查（故刻意不建 FK）。"""
    pk = _create_token(superuser).data["data"]["pk"]
    log = _create_operation_log(superuser, token_pk=pk)
    PersonalAccessToken.objects.filter(pk=pk).delete()

    log.refresh_from_db()
    assert str(log.token_pk) == str(pk)
    assert log.auth_type == OperationLog.AuthType.PAT


def test_logs_and_stats_scoped_by_token_pk(superuser, normal_user):
    """调用记录/统计：精确口径——同一用户的多个凭证互不混算，无凭证标识的历史行不计入。"""
    first = _create_token(superuser).data["data"]["pk"]
    second = _create_token(superuser, name="second").data["data"]["pk"]
    _create_operation_log(superuser, token_pk=first)
    _create_operation_log(superuser, path="/api/identity/role", status_code=1001, token_pk=first)
    _create_operation_log(superuser, token_pk=second)  # 另一凭证的调用，不得混算
    _create_operation_log(superuser)  # 升级前历史行（无凭证标识），不可区分 → 不计入

    factory = APIRequestFactory()
    request = factory.get(f"{TOKENS_URL}/{first}/logs")
    force_authenticate(request, user=superuser)
    response = PersonalAccessTokenViewSet.as_view({"get": "logs"})(request, pk=first)
    assert response.data["code"] == 1000
    data = response.data["data"]
    assert data["total"] == 2
    assert {item["path"] for item in data["results"]} == {"/api/identity/user", "/api/identity/role"}
    assert all(item["creator"]["pk"] == superuser.pk for item in data["results"])

    # 另一凭证只见自己的那 1 条
    request = APIRequestFactory().get(f"{TOKENS_URL}/{second}/logs")
    force_authenticate(request, user=superuser)
    response = PersonalAccessTokenViewSet.as_view({"get": "logs"})(request, pk=second)
    assert response.data["data"]["total"] == 1

    # stats：近 7 天 total=2、失败（status_code != 1000）=1
    request = APIRequestFactory().get(f"{TOKENS_URL}/{first}/stats")
    force_authenticate(request, user=superuser)
    response = PersonalAccessTokenViewSet.as_view({"get": "stats"})(request, pk=first)
    assert response.data["code"] == 1000
    assert response.data["data"]["total"] == 2
    assert response.data["data"]["failed"] == 1

    # 他人凭证：取值域保护（项目 Http404 统一转业务 400：地址错误或数据权限不允许）
    other = _create_token(normal_user).data["data"]["pk"]
    request = APIRequestFactory().get(f"{TOKENS_URL}/{other}/logs")
    force_authenticate(request, user=superuser)
    with transaction.atomic():
        response = PersonalAccessTokenViewSet.as_view({"get": "logs"})(request, pk=other)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.data["code"] == 400


# ---------------------------------------------------------------------------
# scope 覆盖个人凭证端点：绑定管理端点使用统一权限类，scope 不是绕过面
# ---------------------------------------------------------------------------


def test_scope_enforced_on_oauth_binding_endpoints(superuser):
    """OAuth 绑定端点（白名单个人凭证）同样执行 PAT scope 校验。

    这些端点已在 ``PERMISSION_WHITE_URL`` 中（不依赖菜单权限），但必须走项目
    统一权限类：scope 限制的是凭证本身，个人端点不应成为绕过面。
    """
    from identity.views.auth.oauth import OAuthBindingsAPIView

    view = OAuthBindingsAPIView.as_view()
    url = "/api/identity/auth/oauth/bindings"

    # scope 不含该路径 → 403（凭证范围外）；异常路径按既有模式包 atomic
    narrow = _create_token(superuser, name="narrow", scopes=["GET /api/identity/user"]).data["data"]["token"]
    request = APIRequestFactory().get(url, HTTP_AUTHORIZATION=f"Pat {narrow}")
    with transaction.atomic():
        response = view(request)
    assert response.status_code == status.HTTP_403_FORBIDDEN

    # 空 scope = 不限（向后兼容默认口径）→ 放行
    wide = _create_token(superuser, name="wide").data["data"]["token"]
    request = APIRequestFactory().get(url, HTTP_AUTHORIZATION=f"Pat {wide}")
    response = view(request)
    assert response.status_code == status.HTTP_200_OK
    assert response.data["code"] == 1000


def test_scope_entry_length_and_count_limits(superuser):
    """scope 写入口径：单条长度与条目数设上限（逐请求执行的正则属攻击面）。"""
    # 超长单条 → 400
    request = APIRequestFactory().post(TOKENS_URL, {"name": "long-scope", "scopes": ["a" * 300]}, format="json")
    force_authenticate(request, user=superuser)
    with transaction.atomic():
        response = PersonalAccessTokenViewSet.as_view({"post": "create"})(request)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not PersonalAccessToken.objects.filter(name="long-scope").exists()

    # 超量条目 → 400
    request = APIRequestFactory().post(
        TOKENS_URL, {"name": "many-scope", "scopes": [f"/api/x{i}" for i in range(300)]}, format="json"
    )
    force_authenticate(request, user=superuser)
    with transaction.atomic():
        response = PersonalAccessTokenViewSet.as_view({"post": "create"})(request)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not PersonalAccessToken.objects.filter(name="many-scope").exists()


def test_pat_of_soft_deleted_user_rejected(superuser):
    """软删用户的机器凭证必须失效（离职/违规账号软删后 PAT 仍可用的历史缺口）。"""
    response = _create_token(superuser)
    plain = response.data["data"]["token"]
    superuser.delete()  # 软删只写 deleted_at，不改 is_active
    superuser.refresh_from_db()
    assert superuser.deleted_at is not None and superuser.is_active

    with pytest.raises(AuthenticationFailed):
        _auth_request(plain)
