# -*- coding: utf-8 -*-
"""server/middleware.py 单元测试。

覆盖：
1. SQLCountMiddleware 仅在 DEBUG 下启用，启用时输出 X-SQL-COUNT；
2. StartMiddleware / EndMiddleware 仅在 DEBUG_DEV 下启用；
3. RequestMiddleware 生成/透传 X-Request-Id 并设置 thread-local request；
4. RefererCheckMiddleware 的放行与拦截分支；
5. ：双模中间件 async 链（__acall__）与 sync 链行为等价
   current_request 经 contextvars + sync_to_async 在同步视图线程可读。
"""

import asyncio
import json
import logging
import re

import pytest
from asgiref.sync import sync_to_async
from django.core.exceptions import MiddlewareNotUsed
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, override_settings

from server.middleware import (
    EndMiddleware,
    ModuleGateMiddleware,
    RefererCheckMiddleware,
    RequestMiddleware,
    RuntimePluginHttpInterceptorMiddleware,
    RuntimePluginRouteMiddleware,
    SQLCountMiddleware,
    StartMiddleware,
)
from server.utils import get_current_request

pytestmark = pytest.mark.django_db

rf = RequestFactory()


def _response():
    return HttpResponse("ok")


async def _async_response(request):
    return HttpResponse("ok")


class TestSQLCountMiddleware:
    def test_disabled_without_debug(self):
        with pytest.raises(MiddlewareNotUsed):
            SQLCountMiddleware(lambda r: _response())

    @override_settings(DEBUG=True)
    def test_enabled_with_debug_sets_header(self):
        middleware = SQLCountMiddleware(lambda r: _response())
        response = middleware(rf.get("/api/identity/user"))
        assert response["X-SQL-COUNT"] == "-2"  # 空查询列表 len-2


class TestStartEndMiddleware:
    def test_start_disabled_without_debug_dev(self):
        with pytest.raises(MiddlewareNotUsed):
            StartMiddleware(lambda r: _response())

    def test_end_disabled_without_debug_dev(self):
        with pytest.raises(MiddlewareNotUsed):
            EndMiddleware(lambda r: _response())

    @override_settings(DEBUG_DEV=True)
    def test_start_sets_time_attributes(self):
        start = StartMiddleware(lambda r: _response())
        request = rf.get("/api/identity/user")
        start(request)
        assert hasattr(request, "_s_time_start")
        assert hasattr(request, "_s_time_end")

    @override_settings(DEBUG_DEV=True)
    def test_end_sets_time_attributes(self):
        end = EndMiddleware(lambda r: _response())
        request = rf.get("/api/identity/user")
        end(request)
        assert hasattr(request, "_e_time_start")
        assert hasattr(request, "_e_time_end")

    @override_settings(DEBUG_DEV=True)
    def test_health_path_returns_timing_info(self):
        class JsonResponse(HttpResponse):
            data = {"code": 1000}

        def handler(request):
            request._e_time_start = 1.0
            request._e_time_end = 2.0
            return JsonResponse('{"code": 1000}', content_type="application/json")

        chain = StartMiddleware(EndMiddleware(handler))
        request = rf.get("/api/common/api/health")
        response = chain(request)
        body = response.content.decode()
        # health 探活返回三段耗时，便于定位慢在中间件还是视图
        assert "pre_middleware_time" in body
        assert "api_time" in body
        assert "post_middleware_time" in body


class TestRequestMiddleware:
    def test_generates_request_uuid(self):
        middleware = RequestMiddleware(lambda r: _response())
        request = rf.get("/api/identity/user")
        response = middleware(request)
        assert str(request.request_uuid) == response["X-Request-Id"]
        assert get_current_request() is request

    def test_reuses_upstream_request_id(self):
        middleware = RequestMiddleware(lambda r: _response())
        request = rf.get("/api/identity/user", HTTP_X_REQUEST_ID="gw-abc-123")
        response = middleware(request)
        assert request.request_uuid == "gw-abc-123"
        assert response["X-Request-Id"] == "gw-abc-123"

    def test_sanitizes_upstream_request_id(self):
        """上游 ID 中的非法字符被剔除，且超长截断到 64 位"""
        middleware = RequestMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_X_REQUEST_ID="abc<script>!" + "x" * 100)
        middleware(request)
        assert request.request_uuid == ("abcscript" + "x" * 100)[:64]
        assert len(request.request_uuid) == 64

    def test_empty_upstream_id_generates_new(self):
        middleware = RequestMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_X_REQUEST_ID="")
        middleware(request)
        assert request.request_uuid


class TestRefererCheckMiddleware:
    def test_disabled_by_default(self):
        with pytest.raises(MiddlewareNotUsed):
            RefererCheckMiddleware(lambda r: _response())

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_allows_request_without_referer(self):
        middleware = RefererCheckMiddleware(lambda r: _response())
        assert middleware(rf.get("/")).status_code == 200

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_allows_same_host_referer(self):
        middleware = RefererCheckMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_REFERER="https://testserver/login", HTTP_HOST="testserver")
        assert middleware(request).status_code == 200

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_allows_same_host_referer_with_path_prefix(self):
        """http(s):// 前缀被剥掉后再比较，其余路径不受影响"""
        middleware = RefererCheckMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_REFERER="http://testserver/", HTTP_HOST="testserver")
        assert middleware(request).status_code == 200

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_rejects_lookalike_host_suffix(self):
        """对抗性：站点名相同但域名不同（testserver.evil.com）必须拒绝。"""
        middleware = RefererCheckMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_REFERER="https://testserver.evil.com/login", HTTP_HOST="testserver")
        assert middleware(request).status_code == 403

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_allows_bare_host_referer(self):
        """裸 host（无路径）仍放行：锚定不能收紧到只认 `host/`。"""
        middleware = RefererCheckMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_REFERER="https://testserver", HTTP_HOST="testserver")
        assert middleware(request).status_code == 200

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_rejects_foreign_referer(self):
        middleware = RefererCheckMiddleware(lambda r: _response())
        request = rf.get("/", HTTP_REFERER="https://evil.example.com/x", HTTP_HOST="testserver")
        response = middleware(request)
        assert response.status_code == 403
        assert "CSRF" in response.content.decode()


class TestAsyncMiddlewareChain:
    """双模中间件在 async 链上的行为与 sync 链等价。"""

    def test_request_middleware_acall_equivalence(self):
        middleware = RequestMiddleware(_async_response)
        request = rf.get("/api/identity/user", HTTP_X_REQUEST_ID="gw-abc-123")
        response = asyncio.run(middleware(request))
        assert request.request_uuid == "gw-abc-123"
        assert response["X-Request-Id"] == "gw-abc-123"

    def test_acall_request_visible_in_sync_view_thread(self):
        """contextvars 传播实证：__acall__ 写入的 current_request
        在同步视图线程（经 sync_to_async 的 context 复制）可读。"""

        async def handler(request):
            def _view():
                assert get_current_request() is request
                return _response()

            return await sync_to_async(_view, thread_sensitive=True)()

        middleware = RequestMiddleware(handler)
        request = rf.get("/api/identity/user")
        asyncio.run(middleware(request))

    def test_acall_generates_uuid_when_upstream_empty(self):
        middleware = RequestMiddleware(_async_response)
        request = rf.get("/")
        response = asyncio.run(middleware(request))
        assert request.request_uuid
        assert response["X-Request-Id"] == str(request.request_uuid)

    def test_module_gate_acall_returns_404(self, monkeypatch):
        from common.core import modules as modules_mod

        monkeypatch.setattr(
            modules_mod, "match_disabled_module", lambda path: "chat" if path.startswith("/api/chat") else None
        )
        middleware = ModuleGateMiddleware(_async_response)
        middleware.patterns = [re.compile("^/api/chat")]
        response = asyncio.run(middleware(rf.get("/api/chat/messages")))
        assert response.status_code == 404

        request = rf.get("/api/identity/user")
        assert asyncio.run(middleware(request)).status_code == 200

    def test_module_gate_sync_chain_unchanged(self, monkeypatch):
        """sync 链（WSGI / 测试 client）行为不回归。"""
        from common.core import modules as modules_mod

        monkeypatch.setattr(modules_mod, "match_disabled_module", lambda path: "chat")
        middleware = ModuleGateMiddleware(lambda r: _response())
        middleware.patterns = [re.compile("^/api/chat")]
        assert middleware(rf.get("/api/chat/messages")).status_code == 404

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_referer_check_acall_rejects_foreign(self):
        middleware = RefererCheckMiddleware(_async_response)
        request = rf.get("/", HTTP_REFERER="https://evil.example.com/x", HTTP_HOST="testserver")
        response = asyncio.run(middleware(request))
        assert response.status_code == 403

    @override_settings(REFERER_CHECK_ENABLED=True)
    def test_referer_check_acall_allows_same_host(self):
        middleware = RefererCheckMiddleware(_async_response)
        request = rf.get("/", HTTP_REFERER="https://testserver/login", HTTP_HOST="testserver")
        assert asyncio.run(middleware(request)).status_code == 200


class TestRuntimePluginHttpInterceptorMiddleware:
    """标准扩展点 core.http.interceptor 的宿主消费点（请求短路 / 响应改写 / 异常隔离）。"""

    @pytest.fixture(autouse=True)
    def _reset_extensions(self):
        from common.core.plugin.extension_points import reset_extension_points

        reset_extension_points()
        yield
        reset_extension_points()

    @staticmethod
    def _register(cid, provider, **kwargs):
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import HTTP_INTERCEPTOR_POINT

        return get_extension_hub().register(HTTP_INTERCEPTOR_POINT, cid, provider, **kwargs)

    def test_no_contribution_bypasses_chain(self):
        called = []

        def get_response(request):
            called.append(request.path)
            return HttpResponse("ok")

        middleware = RuntimePluginHttpInterceptorMiddleware(get_response)
        response = middleware(rf.get("/api/identity/user"))
        assert response.content == b"ok"
        assert called == ["/api/identity/user"]

    def test_request_phase_short_circuits_on_http_response(self):
        called = []
        seen = {}

        def interceptor(request, context=None):
            seen["phase"] = context["phase"]
            seen["response"] = context["response"]
            seen["path"] = request.path
            if context["phase"] == "request":
                return HttpResponse("blocked", status=403)
            return None

        self._register("unit.http_block", interceptor)
        middleware = RuntimePluginHttpInterceptorMiddleware(lambda request: called.append(1) or HttpResponse("ok"))
        response = middleware(rf.get("/api/secret"))
        assert response.status_code == 403
        assert response.content == b"blocked"
        assert called == []
        assert seen == {"phase": "request", "response": None, "path": "/api/secret"}

    def test_response_phase_mutates_header_in_place(self):
        def interceptor(request, context=None):
            if context["phase"] == "response":
                context["response"]["X-Plugin-Audit"] = "1"
            return None

        self._register("unit.http_header", interceptor)
        middleware = RuntimePluginHttpInterceptorMiddleware(lambda request: HttpResponse("ok"))
        response = middleware(rf.get("/api/identity/user"))
        assert response.status_code == 200
        assert response["X-Plugin-Audit"] == "1"

    def test_response_phase_can_replace_response(self):
        def interceptor(request, context=None):
            if context["phase"] == "response":
                return HttpResponse("replaced", status=202)
            return None

        self._register("unit.http_replace", interceptor)
        middleware = RuntimePluginHttpInterceptorMiddleware(lambda request: HttpResponse("ok"))
        response = middleware(rf.get("/api/identity/user"))
        assert response.status_code == 202
        assert response.content == b"replaced"

    def test_provider_exception_is_isolated(self):
        def broken(request, context=None):
            raise RuntimeError("interceptor boom")

        self._register("unit.http_broken", broken)
        middleware = RuntimePluginHttpInterceptorMiddleware(lambda request: HttpResponse("ok"))
        response = middleware(rf.get("/api/identity/user"))
        assert response.status_code == 200
        assert response.content == b"ok"

    def test_non_http_response_return_is_ignored(self):
        def interceptor(request, context=None):
            return {"ignored": True} if context["phase"] == "request" else "ignored"

        self._register("unit.http_invalid", interceptor)
        middleware = RuntimePluginHttpInterceptorMiddleware(lambda request: HttpResponse("ok"))
        response = middleware(rf.get("/api/identity/user"))
        assert response.status_code == 200
        assert response.content == b"ok"

    def test_priority_order_and_multiple_contributions(self):
        order = []

        def first(request, context=None):
            order.append("first")
            return None

        def second(request, context=None):
            order.append("second")
            return None

        self._register("unit.http_low", second, priority=0)
        self._register("unit.http_high", first, priority=10)
        middleware = RuntimePluginHttpInterceptorMiddleware(lambda request: HttpResponse("ok"))
        middleware(rf.get("/api/identity/user"))
        # 请求 + 响应两个阶段各按 priority 降序执行一次
        assert order == ["first", "second", "first", "second"]

    def test_async_chain_short_circuit_and_response_mutation(self):
        def interceptor(request, context=None):
            if context["phase"] == "request" and request.path == "/api/blocked":
                return HttpResponse("blocked", status=403)
            if context["phase"] == "response":
                context["response"]["X-Plugin-Audit"] = "async"
            return None

        self._register("unit.http_async", interceptor)

        async def async_get_response(request):
            return HttpResponse("ok")

        middleware = RuntimePluginHttpInterceptorMiddleware(async_get_response)
        blocked = asyncio.run(middleware(rf.get("/api/blocked")))
        assert blocked.status_code == 403
        allowed = asyncio.run(middleware(rf.get("/api/identity/user")))
        assert allowed.status_code == 200
        assert allowed["X-Plugin-Audit"] == "async"

    def test_async_chain_bypasses_without_contributions(self):
        called = []

        async def async_get_response(request):
            called.append(request.path)
            return HttpResponse("ok")

        middleware = RuntimePluginHttpInterceptorMiddleware(async_get_response)
        response = asyncio.run(middleware(rf.get("/api/identity/user")))
        assert response.content == b"ok"
        assert called == ["/api/identity/user"]

    def test_middleware_registered_in_settings_chain(self):
        from django.conf import settings

        paths = list(settings.MIDDLEWARE)
        assert "server.middleware.RuntimePluginHttpInterceptorMiddleware" in paths
        interceptor_index = paths.index("server.middleware.RuntimePluginHttpInterceptorMiddleware")
        auth_index = paths.index("django.contrib.auth.middleware.AuthenticationMiddleware")
        route_index = paths.index("server.middleware.RuntimePluginRouteMiddleware")
        assert auth_index < interceptor_index < route_index


class TestRuntimePluginRouteMiddlewarePlacement:
    """runtime 路由命中响应必须经过外层安全 / 日志中间件的响应阶段。"""

    @pytest.fixture(autouse=True)
    def _clean_routes(self):
        from common.core.plugin.routes import reset_runtime_routes

        reset_runtime_routes()
        yield
        reset_runtime_routes()

    def test_route_middleware_after_csp_and_api_logging_before_end(self):
        from django.conf import settings

        paths = list(settings.MIDDLEWARE)
        auth_index = paths.index("django.contrib.auth.middleware.AuthenticationMiddleware")
        interceptor_index = paths.index("server.middleware.RuntimePluginHttpInterceptorMiddleware")
        csp_index = paths.index("csp.middleware.CSPMiddleware")
        api_log_index = paths.index("common.core.middleware.ApiLoggingMiddleware")
        route_index = paths.index("server.middleware.RuntimePluginRouteMiddleware")
        end_index = paths.index("server.middleware.EndMiddleware")
        assert auth_index < interceptor_index < csp_index < api_log_index < route_index < end_index

    def test_runtime_route_response_gets_security_headers(self):
        from django.contrib.auth import get_user_model
        from django.test import Client

        from common.core.plugin.routes import get_runtime_route_registry

        get_runtime_route_registry().register(
            r"^/api/acme/runtime-probe$",
            lambda request: HttpResponse("probe"),
            methods=("GET",),
            package_id="acme",
        )
        client = Client()
        anonymous = client.get("/api/acme/runtime-probe", HTTP_USER_AGENT="pytest-agent")
        assert anonymous.status_code == 401
        user = get_user_model().objects.create_user(username="runtime-route-user", password="pytest-pass")
        client.force_login(user)
        response = client.get("/api/acme/runtime-probe", HTTP_USER_AGENT="pytest-agent")
        assert response.status_code == 200
        assert response.content == b"probe"
        assert response.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert (
            "Content-Security-Policy" in response.headers or "Content-Security-Policy-Report-Only" in response.headers
        )


class TestMiddlewareChainAsyncCapability:
    """链上中间件 async 能力盘点守护。

    口径：生产挂载的每一项必须声明 async 能力（双模或原生 async），防新增同步
    中间件悄悄回退到「每请求 sync→async 线程交接」（容量膝点回退）；DEBUG-only
    三项显式保持同步，以白名单固化「有意为之」——白名单项若将来
    变成生产挂载（测试设置下不再 MiddlewareNotUsed），盘点会直接失败，强制重新评估。
    """

    #: DEBUG-only 三项显式保持同步（生产 MiddlewareNotUsed，改造零收益）
    EXPLICIT_SYNC_ALLOWLIST = {
        "server.middleware.StartMiddleware",
        "server.middleware.EndMiddleware",
        "server.middleware.SQLCountMiddleware",
    }

    def test_every_production_middleware_declares_async_capability(self):
        from django.conf import settings
        from django.utils.module_loading import import_string

        sync_gaps = []
        for path in settings.MIDDLEWARE:
            clazz = import_string(path)
            try:
                clazz(lambda r: _response())
            except MiddlewareNotUsed:
                # 测试设置下未启用（RefererCheck 默认关等）：不构成生产挂载面
                continue
            if not getattr(clazz, "async_capable", False):
                sync_gaps.append(path)
        assert not sync_gaps, f"生产链上中间件未声明 async 能力（须双模化）：{sync_gaps}"

    def test_explicit_sync_allowlist_stays_debug_only(self):
        """白名单项必须保持「生产不挂载 + 未声明 async」的显式同步边界。"""
        from django.conf import settings
        from django.utils.module_loading import import_string

        assert self.EXPLICIT_SYNC_ALLOWLIST <= set(settings.MIDDLEWARE)
        for path in self.EXPLICIT_SYNC_ALLOWLIST:
            clazz = import_string(path)
            with pytest.raises(MiddlewareNotUsed):
                clazz(lambda r: _response())
            assert not getattr(clazz, "async_capable", False), path


class TestRuntimePluginRouteAuth:
    """runtime 路由鉴权：public 声明、权限点映射与 XADMIN_RUNTIME_ROUTE_AUTH 环境限制。"""

    PATTERN = r"^/api/xadmin-ext/acme/items$"

    @pytest.fixture(autouse=True)
    def _isolate(self, monkeypatch):
        import server.middleware as middleware_module
        from common.core.plugin.routes import reset_runtime_routes

        monkeypatch.delenv("XADMIN_RUNTIME_ROUTE_AUTH", raising=False)
        monkeypatch.delenv("XADMIN_DEV_MODE", raising=False)
        monkeypatch.setattr(middleware_module, "_route_auth_warning_emitted", False)
        reset_runtime_routes()
        yield
        reset_runtime_routes()

    @staticmethod
    def _user(*, authenticated=True, superuser=False):
        return type("User", (), {"is_authenticated": authenticated, "is_superuser": superuser})()

    def _register(self, metadata=None, *, methods=("GET",)):
        from common.core.plugin.routes import get_runtime_route_registry

        return get_runtime_route_registry().register(
            self.PATTERN,
            lambda request: JsonResponse({"ok": True}),
            methods=methods,
            package_id="acme",
            metadata=metadata,
        )

    def _middleware(self, *, async_mode=False):
        if async_mode:
            return RuntimePluginRouteMiddleware(_async_response)
        return RuntimePluginRouteMiddleware(lambda request: HttpResponse("fallback"))

    def _request(self, path="/api/xadmin-ext/acme/items", *, user=None):
        request = rf.get(path)
        if user is not None:
            # 本组旧用例只验证认证之后的权限码判定；用工装替代前置认证，真实登录 /
            # Cookie / CSRF 全链路见 test_runtime_route_auth.py。
            from rest_framework.test import force_authenticate

            force_authenticate(request, user=user)
        return request

    def test_anonymous_non_public_returns_401(self):
        self._register({})
        response = self._middleware()(self._request())
        assert response.status_code == 401
        assert json.loads(response.content) == {"code": 1001, "detail": "未登录或登录已过期", "data": None}

    def test_public_route_allows_anonymous_only_with_requires_auth_false(self):
        self._register({"public": True, "requires_auth": False})
        response = self._middleware()(self._request())
        assert response.status_code == 200
        assert json.loads(response.content) == {"ok": True}

    def test_public_flag_without_requires_auth_false_still_requires_login(self):
        self._register({"public": True})
        response = self._middleware()(self._request())
        assert response.status_code == 401

    def test_permission_route_denies_user_without_code(self, monkeypatch):
        import common.core.permission as permission_module

        self._register({"permission": "list:SystemCodeGen"})
        monkeypatch.setattr(permission_module, "get_user_permission_codes", lambda user, method=None: set())
        response = self._middleware()(self._request(user=self._user()))
        assert response.status_code == 403
        assert json.loads(response.content) == {"code": 1001, "detail": "无权访问该插件路由", "data": None}

    def test_permission_route_allows_user_with_code(self, monkeypatch):
        import common.core.permission as permission_module

        self._register({"permission": "list:SystemCodeGen"})
        seen = {}
        monkeypatch.setattr(
            permission_module,
            "get_user_permission_codes",
            lambda user, method=None: seen.update(method=method) or {"list:SystemCodeGen"},
        )
        response = self._middleware()(self._request(user=self._user()))
        assert response.status_code == 200
        assert seen["method"] == "GET"

    @pytest.mark.parametrize("codes", [{"*"}, {"list:*"}, {"list.*"}])
    def test_permission_route_supports_wildcard_codes(self, monkeypatch, codes):
        import common.core.permission as permission_module

        self._register({"permission": "list:SystemCodeGen"})
        monkeypatch.setattr(permission_module, "get_user_permission_codes", lambda user, method=None: codes)
        response = self._middleware()(self._request(user=self._user()))
        assert response.status_code == 200

    def test_permission_route_allows_superuser(self, monkeypatch):
        import common.core.permission as permission_module

        self._register({"permission": "list:SystemCodeGen"})

        def _should_not_call(user, method=None):
            raise AssertionError("superuser 不应查询权限码")

        monkeypatch.setattr(permission_module, "get_user_permission_codes", _should_not_call)
        response = self._middleware()(self._request(user=self._user(superuser=True)))
        assert response.status_code == 200

    def test_permission_lookup_exception_fails_closed(self, monkeypatch):
        import common.core.permission as permission_module

        self._register({"permission": "list:SystemCodeGen"})

        def _boom(user, method=None):
            raise RuntimeError("permission db down")

        monkeypatch.setattr(permission_module, "get_user_permission_codes", _boom)
        response = self._middleware()(self._request(user=self._user()))
        assert response.status_code == 403

    @override_settings(DEBUG=False)
    def test_auth_switch_ignored_without_debug_and_warns_once(self, monkeypatch, caplog):
        monkeypatch.setenv("XADMIN_RUNTIME_ROUTE_AUTH", "0")
        self._register({})
        middleware = self._middleware()
        with caplog.at_level(logging.WARNING):
            first = middleware(self._request())
            second = middleware(self._request())
        assert first.status_code == 401
        assert second.status_code == 401
        warnings = [record for record in caplog.records if "XADMIN_RUNTIME_ROUTE_AUTH" in record.getMessage()]
        assert len(warnings) == 1
        assert "XADMIN_RUNTIME_ROUTE_AUTH=0" in warnings[0].getMessage()

    @override_settings(DEBUG=True)
    def test_auth_switch_allowed_in_debug(self, monkeypatch):
        monkeypatch.setenv("XADMIN_RUNTIME_ROUTE_AUTH", "false")
        self._register({})
        response = self._middleware()(self._request())
        assert response.status_code == 200

    @override_settings(DEBUG=False)
    def test_auth_switch_allowed_with_dev_mode(self, monkeypatch):
        monkeypatch.setenv("XADMIN_RUNTIME_ROUTE_AUTH", "off")
        monkeypatch.setenv("XADMIN_DEV_MODE", "true")
        self._register({})
        response = self._middleware()(self._request())
        assert response.status_code == 200

    def test_async_chain_public_and_permission(self, monkeypatch):
        import common.core.permission as permission_module

        self._register({"public": True, "requires_auth": False})
        middleware = self._middleware(async_mode=True)
        anonymous = asyncio.run(middleware(self._request()))
        assert anonymous.status_code == 200
        assert json.loads(anonymous.content) == {"ok": True}

        from common.core.plugin.routes import reset_runtime_routes

        reset_runtime_routes()
        self._register({"permission": "list:SystemCodeGen"})
        monkeypatch.setattr(permission_module, "get_user_permission_codes", lambda user, method=None: set())
        denied = asyncio.run(middleware(self._request(user=self._user())))
        assert denied.status_code == 403
        monkeypatch.setattr(
            permission_module, "get_user_permission_codes", lambda user, method=None: {"list:SystemCodeGen"}
        )
        allowed = asyncio.run(middleware(self._request(user=self._user())))
        assert allowed.status_code == 200
