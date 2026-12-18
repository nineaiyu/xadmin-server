# -*- coding: utf-8 -*-
"""runtime 插件路由的真实认证 / CSRF 集成守护。

不手工赋 ``request.user``、不用 ``force_authenticate``：先走真实登录接口签发
``X-Token`` HttpOnly Cookie，再把该 Cookie 装进一个不含 Django session 的全新
``APIClient``，由 ``RuntimePluginRouteMiddleware`` 经宿主 DRF
``DEFAULT_AUTHENTICATION_CLASSES`` 完成认证与 CSRF/Origin 校验。
"""

import pytest
from django.http import JsonResponse
from django.test import override_settings
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db

LOGIN_URL = "/api/identity/login/basic"
PATH = "/api/xadmin-ext/acme/runtime-auth-items"
PATTERN = r"^/api/xadmin-ext/acme/runtime-auth-items$"


@pytest.fixture
def login_free(settings):
    """关闭登录辅助安全项（验证码 / 加密 / 临时 token），并启用 HttpOnly Cookie 签发。"""
    settings.AUTH_COOKIE_HTTPONLY = True
    settings.SECURITY_LOGIN_CAPTCHA_ENABLED = False
    settings.SECURITY_LOGIN_ENCRYPTED_ENABLED = False
    settings.SECURITY_LOGIN_TEMP_TOKEN_ENABLED = False


@pytest.fixture(autouse=True)
def _isolate_runtime_routes(monkeypatch):
    import server.middleware as middleware_module
    from common.core.plugin.routes import reset_runtime_routes

    monkeypatch.delenv("XADMIN_RUNTIME_ROUTE_AUTH", raising=False)
    monkeypatch.delenv("XADMIN_DEV_MODE", raising=False)
    monkeypatch.setattr(middleware_module, "_route_auth_warning_emitted", False)
    reset_runtime_routes()
    yield
    reset_runtime_routes()


def _register(metadata=None, *, methods=("GET",)):
    """注册 runtime 路由并返回处理器记录的最近一次 request.user.username。"""
    from common.core.plugin.routes import get_runtime_route_registry

    seen = {}

    def handler(request):
        seen["user"] = getattr(request.user, "username", None)
        return JsonResponse({"ok": True, "user": getattr(request.user, "username", None), "method": request.method})

    get_runtime_route_registry().register(
        PATTERN,
        handler,
        methods=methods,
        package_id="acme",
        metadata=metadata or {},
    )
    return seen


def _cookie_only_client():
    """真实登录拿 X-Token Cookie，返回只带该 Cookie（无 sessionid）的独立客户端。"""
    login_client = APIClient(HTTP_USER_AGENT="pytest-agent")
    resp = login_client.post(LOGIN_URL, {"username": "zhangsan", "password": "Test@123456"}, format="json")
    assert resp.status_code == 200, getattr(resp, "data", resp.content)
    cookie = resp.cookies.get("X-Token")
    assert cookie is not None, f"登录响应未签发 X-Token Cookie: {resp.cookies.keys()}"
    client = APIClient(HTTP_USER_AGENT="pytest-agent")
    client.cookies["X-Token"] = cookie.value
    return client


def _create_pat(user, scopes):
    """直接建模创建 PAT，返回明文（不经过手工赋 ``request.user``）。"""
    import uuid

    from common.core.auth import hash_pat_token
    from identity.models.token import PersonalAccessToken

    plain = f"pat_{uuid.uuid4().hex}"
    PersonalAccessToken.objects.create(
        name="runtime-scope",
        token_hash=hash_pat_token(plain),
        token_prefix=plain[:12],
        scopes=scopes,
        creator=user,
    )
    return plain


def _pat_get(path=PATH, token=None):
    return APIClient(HTTP_USER_AGENT="pytest-agent").get(path, HTTP_AUTHORIZATION=f"Pat {token}")


def _drf_probe_get(token):
    """真实 DRF ``IsAuthenticated`` 权限链的对照响应（PAT 认证 + 无节流）。"""
    from rest_framework.test import APIRequestFactory
    from rest_framework.views import APIView

    from common.core.auth import PersonalAccessTokenAuthentication
    from common.core.permission import IsAuthenticated

    class _PatScopeProbeView(APIView):
        authentication_classes = [PersonalAccessTokenAuthentication]
        permission_classes = [IsAuthenticated]
        throttle_classes = []

        def get(self, request):
            return JsonResponse({"ok": True})

    request = APIRequestFactory().get(PATH, HTTP_AUTHORIZATION=f"Pat {token}", HTTP_USER_AGENT="pytest-agent")
    return _PatScopeProbeView.as_view()(request)


class TestRealCookieAuthentication:
    """真实 JWT Cookie 认证链：200 / 401 / 403 与 WWW-Authenticate。"""

    def test_anonymous_gets_401_with_www_authenticate(self):
        seen = _register({})
        response = APIClient(HTTP_USER_AGENT="pytest-agent").get(PATH)
        assert response.status_code == 401
        assert response["WWW-Authenticate"].startswith("Bearer")
        assert response.json() == {"code": 1001, "detail": "未登录或登录已过期", "data": None}
        assert "user" not in seen

    def test_invalid_cookie_gets_401_with_www_authenticate(self):
        _register({})
        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.cookies["X-Token"] = "not-a-valid-token"
        response = client.get(PATH)
        assert response.status_code == 401
        assert response["WWW-Authenticate"].startswith("Bearer")

    def test_real_cookie_login_allows_route_with_authenticated_user(self, normal_user, login_free):
        seen = _register({})
        client = _cookie_only_client()
        response = client.get(PATH)
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["ok"] is True
        assert body["user"] == "zhangsan"
        assert seen["user"] == "zhangsan"

    def test_real_cookie_user_without_permission_gets_403(self, normal_user, login_free, monkeypatch):
        import common.core.permission as permission_module

        _register({"permission": "list:SystemCodeGen"})
        monkeypatch.setattr(permission_module, "get_user_permission_codes", lambda user, method=None: set())
        response = _cookie_only_client().get(PATH)
        assert response.status_code == 403
        assert response.json() == {"code": 1001, "detail": "无权访问该插件路由", "data": None}

    def test_real_cookie_user_with_permission_gets_200(self, normal_user, login_free, monkeypatch):
        import common.core.permission as permission_module

        _register({"permission": "list:SystemCodeGen"})
        monkeypatch.setattr(
            permission_module,
            "get_user_permission_codes",
            lambda user, method=None: {"list:SystemCodeGen"},
        )
        response = _cookie_only_client().get(PATH)
        assert response.status_code == 200
        assert response.json()["user"] == "zhangsan"

    @pytest.mark.parametrize(
        ("metadata", "expected"),
        [
            ({"public": True, "requires_auth": False}, 200),
            ({"public": True}, 401),
            ({"public": True, "requires_auth": True}, 401),
            ({"public": False, "requires_auth": False}, 401),
            ({}, 401),
        ],
    )
    def test_public_and_requires_auth_matrix_for_anonymous(self, metadata, expected):
        _register(metadata)
        response = APIClient(HTTP_USER_AGENT="pytest-agent").get(PATH)
        assert response.status_code == expected

    @override_settings(DEBUG=False)
    def test_auth_switch_disabled_without_debug_is_ignored(self, monkeypatch):
        monkeypatch.setenv("XADMIN_RUNTIME_ROUTE_AUTH", "0")
        _register({})
        response = APIClient(HTTP_USER_AGENT="pytest-agent").get(PATH)
        assert response.status_code == 401

    @override_settings(DEBUG=True)
    def test_auth_switch_disabled_in_debug_allows_anonymous(self, monkeypatch):
        monkeypatch.setenv("XADMIN_RUNTIME_ROUTE_AUTH", "0")
        _register({})
        response = APIClient(HTTP_USER_AGENT="pytest-agent").get(PATH)
        assert response.status_code == 200


class TestRuntimeRouteCsrf:
    """Cookie 通道非安全方法的 CSRF / Origin 强校验（含 enforce_csrf_checks）。"""

    def _post(self, client, **extra):
        client.enforce_csrf_checks = True
        return client.post(PATH, data={}, format="json", **extra)

    def test_post_with_cookie_and_no_origin_is_rejected(self, normal_user, login_free):
        _register({}, methods=("POST",))
        response = self._post(_cookie_only_client())
        assert response.status_code == 403
        detail = response.json()["detail"]
        assert "Origin" in detail or "跨站" in detail

    def test_post_with_cookie_and_untrusted_origin_is_rejected(self, normal_user, login_free):
        _register({}, methods=("POST",))
        response = self._post(_cookie_only_client(), HTTP_ORIGIN="https://evil.example.com")
        assert response.status_code == 403

    def test_post_with_cookie_and_untrusted_referer_is_rejected(self, normal_user, login_free):
        _register({}, methods=("POST",))
        response = self._post(_cookie_only_client(), HTTP_REFERER="https://evil.example.com/page")
        assert response.status_code == 403

    def test_post_with_cookie_and_same_origin_passes_with_enforce_csrf_checks(self, normal_user, login_free):
        seen = _register({}, methods=("POST",))
        response = self._post(_cookie_only_client(), HTTP_ORIGIN="http://testserver")
        assert response.status_code == 200, response.content
        assert response.json()["method"] == "POST"
        assert seen["user"] == "zhangsan"

    def test_post_without_cookie_is_401_not_csrf(self):
        _register({}, methods=("POST",))
        response = self._post(APIClient(HTTP_USER_AGENT="pytest-agent"), HTTP_ORIGIN="http://testserver")
        assert response.status_code == 401


class TestRuntimeRouteAuthPolicy:
    """runtime 路由命中认证后仍消费 ``core.auth.policy``，策略失败/拒绝均 403。"""

    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    def test_policy_deny_rejects_real_cookie_user(self, normal_user, login_free):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AUTH_POLICY_POINT

        get_extension_hub().register(AUTH_POLICY_POINT, "unit.route_deny", lambda *args, **kwargs: False)
        _register({})
        response = _cookie_only_client().get(PATH)
        assert response.status_code == 403
        assert response.json()["detail"] == "无权访问该插件路由"

    def test_policy_provider_exception_rejects_real_cookie_user(self, normal_user, login_free):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import AUTH_POLICY_POINT

        def broken(*args, **kwargs):
            raise RuntimeError("policy boom")

        get_extension_hub().register(AUTH_POLICY_POINT, "unit.route_broken", broken)
        _register({})
        response = _cookie_only_client().get(PATH)
        assert response.status_code == 403
        assert response.json()["detail"] == "无权访问该插件路由"


class TestRuntimeRoutePatScope:
    """PAT scope 在 runtime 路由上复用 ``check_pat_scope``，与普通 DRF 同语义。"""

    def test_pat_with_allowed_scope_gets_200(self, normal_user):
        seen = _register({})
        token = _create_pat(normal_user, [PATH])
        response = _pat_get(token=token)
        assert response.status_code == 200, response.content
        assert response.json()["user"] == "zhangsan"
        assert seen["user"] == "zhangsan"

    def test_pat_scope_denied_even_for_superuser(self, superuser):
        seen = _register({})
        token = _create_pat(superuser, ["/api/identity/user"])
        response = _pat_get(token=token)
        assert response.status_code == 403, response.content
        assert "user" not in seen

    @pytest.mark.parametrize(
        ("scopes", "expected"),
        [
            ([PATH], 200),
            ([f"GET {PATH}"], 200),
            (["/api/identity/user"], 403),
            ([f"POST {PATH}"], 403),
            ([], 200),
        ],
        ids=["path", "method-path", "other-path", "other-method", "empty"],
    )
    def test_pat_scope_matches_drf_is_authenticated(self, superuser, scopes, expected):
        seen = _register({})
        token = _create_pat(superuser, scopes)
        runtime_response = _pat_get(token=token)
        drf_response = _drf_probe_get(token)
        assert runtime_response.status_code == expected, runtime_response.content
        assert drf_response.status_code == expected
        if expected == 200:
            assert runtime_response.json()["user"] == "admin"
            assert seen["user"] == "admin"
        else:
            assert "user" not in seen
            runtime_detail = runtime_response.json()["detail"]
            assert runtime_detail == str(drf_response.data["detail"])
            assert runtime_detail in {"PAT scope does not allow this path", "令牌授权范围不包含该接口"}

    def test_cookie_channel_with_dual_pat_header_is_still_scope_limited(self, normal_user, login_free):
        seen = _register({})
        token = _create_pat(normal_user, ["/api/identity/user"])
        client = _cookie_only_client()
        response = client.get(PATH, HTTP_AUTHORIZATION=f"Pat {token}")
        assert response.status_code == 403, response.content
        assert "user" not in seen

    def test_pat_scope_exception_is_not_fail_open(self, superuser, monkeypatch):
        import common.core.permission as permission_module

        def broken(request):
            raise RuntimeError("scope lookup failed")

        monkeypatch.setattr(permission_module, "check_pat_scope", broken)
        seen = _register({})
        token = _create_pat(superuser, [PATH])
        client = APIClient(raise_request_exception=False, HTTP_USER_AGENT="pytest-agent")
        response = client.get(PATH, HTTP_AUTHORIZATION=f"Pat {token}")
        assert response.status_code == 500
        assert "user" not in seen
