# -*- coding: utf-8 -*-
"""runtime 插件进程内路由注册表、路由中间件与菜单注册 API 单元测试。"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory
from rest_framework.response import Response
from rest_framework.test import force_authenticate
from rest_framework.views import APIView

from common.core.package import PackageManifest, RuntimeDeclaration, SandboxDeclaration, TrustResolver
from common.core.plugin.context import create_plugin_context
from common.core.plugin.extension_points import ExtensionPointRegistry, reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.permissions import (
    EXTENSION_REGISTER,
    ROUTE_REGISTER,
    PermissionPolicy,
    PluginPermissionError,
    reset_permission_audit_hooks,
)
from common.core.plugin.route_prefix import pattern_has_reserved_prefix
from common.core.plugin.routes import (
    RouteMatch,
    RouteRecord,
    RuntimeRouteError,
    RuntimeRouteRegistry,
    describe_runtime_routes,
    get_runtime_route_registry,
    reset_runtime_routes,
)
from common.core.plugin.standard_points import MENU_PROVIDER_POINT
from server.middleware import RuntimePluginRouteMiddleware

rf = RequestFactory()


class _AuthUser:
    is_authenticated = True


_AUTH_USER = _AuthUser()


def _auth(request):
    force_authenticate(request, user=_AUTH_USER)
    return request


@pytest.fixture(autouse=True)
def _clean_runtime_state():
    reset_runtime_routes()
    reset_extension_points()
    reset_permission_audit_hooks()
    yield
    reset_runtime_routes()
    reset_extension_points()
    reset_permission_audit_hooks()


def _manifest(package_id="acme_routes", *, permissions=(), runtime=None):
    return PackageManifest(
        id=package_id,
        name="Acme Routes",
        version="1.0.0",
        kind="third-party",
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(),
        runtime=runtime or RuntimeDeclaration(),
        root=Path(),
    )


def _item_handler(request, pk=None):
    return JsonResponse({"pk": pk, "method": request.method})


def _menu_node(name="acme-page", path="/acme/page"):
    return {"name": name, "path": path, "meta": {"title": name}}


def _menu_context(package_id="acme_routes", *, registry=None):
    return create_plugin_context(
        _manifest(package_id, permissions=(EXTENSION_REGISTER,)),
        policy=PermissionPolicy(dev_mode=True),
        registry=registry,
    )


class EchoAPIView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request, pk=None):
        return Response({"pk": pk, "method": request.method})


class TestRuntimeRouteRegistry:
    def test_register_match_and_describe(self):
        registry = RuntimeRouteRegistry()
        record = registry.register(
            r"^/api/acme/items/(?P<pk>[^/]+)$",
            _item_handler,
            methods=("get",),
            package_id="acme",
            name="item-detail",
            metadata={"source": "unit"},
        )
        assert isinstance(record, RouteRecord)
        assert record.pattern == r"^/api/acme/items/(?P<pk>[^/]+)$"
        assert record.methods == ("GET",)
        assert record.package_id == "acme"
        assert record.name == "item-detail"
        assert record.metadata == {"source": "unit"}
        assert registry.has_routes() is True

        match = registry.match("/api/acme/items/42", "get")
        assert isinstance(match, RouteMatch)
        assert match.route is record
        assert match.kwargs == {"pk": "42"}
        assert match.path == "/api/acme/items/42"
        assert match.method == "GET"
        assert registry.match("/api/acme/items/42", "POST") is None
        assert registry.match("/api/other", "GET") is None

        described = registry.describe()
        assert described == [
            {
                "pattern": r"^/api/acme/items/(?P<pk>[^/]+)$",
                "methods": ["GET"],
                "package_id": "acme",
                "name": "item-detail",
                "metadata": {"source": "unit"},
                "handler": described[0]["handler"],
            }
        ]
        assert "item_handler" in described[0]["handler"]

    def test_methods_none_matches_all_methods(self):
        registry = RuntimeRouteRegistry()
        record = registry.register(r"^/api/acme/any$", _item_handler, package_id="acme")
        assert record.methods is None
        for method in ("GET", "POST", "DELETE", "patch"):
            match = registry.match("/api/acme/any", method)
            assert match is not None
            assert match.method == method.upper()

    @pytest.mark.parametrize("pattern", ["", "   ", "(", "[unclosed"])
    def test_invalid_pattern_raises(self, pattern):
        registry = RuntimeRouteRegistry()
        with pytest.raises(RuntimeRouteError):
            registry.register(pattern, _item_handler)
        assert registry.has_routes() is False

    @pytest.mark.parametrize("methods", [("GET", "BREW"), (), [], "GET", (123,), (None,)])
    def test_invalid_methods_raise(self, methods):
        registry = RuntimeRouteRegistry()
        with pytest.raises(ValueError):
            registry.register(r"^/api/acme/x$", _item_handler, methods=methods)
        assert registry.has_routes() is False

    def test_non_callable_handler_raises_type_error(self):
        registry = RuntimeRouteRegistry()
        with pytest.raises(TypeError):
            registry.register(r"^/api/acme/x$", "not-callable")

    def test_duplicate_conflict_and_replace_keeps_order(self):
        registry = RuntimeRouteRegistry()

        def first(request):
            return JsonResponse({"which": "first"})

        def second(request):
            return JsonResponse({"which": "second"})

        def replacement(request):
            return JsonResponse({"which": "replacement"})

        registry.register(r"^/api/acme/first$", first, methods=("GET",), package_id="acme")
        registry.register(r"^/api/acme/second$", second, methods=("GET",), package_id="acme")
        with pytest.raises(RuntimeRouteError):
            registry.register(r"^/api/acme/first$", second, methods=("GET",), package_id="other")

        replaced = registry.register(
            r"^/api/acme/first$", replacement, methods=("GET",), package_id="acme", replace=True
        )
        assert [item.pattern for item in registry.list_routes()] == [
            r"^/api/acme/first$",
            r"^/api/acme/second$",
        ]
        match = registry.match("/api/acme/first", "GET")
        assert match is not None
        assert match.route is replaced
        assert match.route.handler is replacement

    def test_registration_order_first_match_wins(self):
        registry = RuntimeRouteRegistry()
        registry.register(r"^/api/acme/", lambda request: HttpResponse("prefix"), package_id="acme")
        registry.register(r"^/api/acme/items$", lambda request: HttpResponse("exact"), package_id="acme")
        match = registry.match("/api/acme/items", "GET")
        assert match is not None
        assert match.route.handler(None).content == b"prefix"

    def test_unregister_and_unregister_route(self):
        registry = RuntimeRouteRegistry()
        registry.register(r"^/api/acme/a$", _item_handler, methods=("GET",), package_id="acme")
        registry.register(r"^/api/acme/a$", _item_handler, methods=("POST",), package_id="acme")
        registry.register(r"^/api/acme/b$", _item_handler, package_id="acme")
        registry.register(r"^/api/other$", _item_handler, package_id="other")

        assert registry.unregister_route("acme", r"^/api/acme/a$", ("GET",)) == 1
        assert registry.unregister_route("acme", r"^/api/acme/a$", ("GET",)) == 0
        assert registry.match("/api/acme/a", "GET") is None
        assert registry.match("/api/acme/a", "POST") is not None

        assert registry.unregister_route("acme", r"^/api/acme/b$", None) == 1
        assert registry.unregister("acme", r"^/api/acme/a$") == 1
        assert registry.unregister("acme") == 0
        assert registry.unregister("other") == 1
        assert registry.has_routes() is False

    def test_discard_removes_only_same_record(self):
        registry = RuntimeRouteRegistry()
        record = registry.register(r"^/api/acme/a$", _item_handler, package_id="acme")
        replacement = registry.register(
            r"^/api/acme/a$", lambda request: HttpResponse("new"), package_id="acme", replace=True
        )
        assert registry.discard(record) is False
        assert registry.match("/api/acme/a", "GET").route is replacement
        assert registry.discard(replacement) is True
        assert registry.has_routes() is False

    def test_snapshots_are_copies_and_clear(self):
        registry = RuntimeRouteRegistry()
        record = registry.register(r"^/api/acme/a$", _item_handler, package_id="acme", metadata={"k": 1})
        routes = registry.list_routes()
        routes.clear()
        assert len(registry.list_routes()) == 1
        described = registry.describe()
        described[0]["metadata"]["k"] = 2
        assert record.metadata == {"k": 1}
        registry.clear()
        assert registry.has_routes() is False

    def test_singleton_and_reset(self):
        first = get_runtime_route_registry()
        assert get_runtime_route_registry() is first
        first.register(r"^/api/acme/singleton$", _item_handler, package_id="acme")
        reset_runtime_routes()
        assert get_runtime_route_registry() is first
        assert first.has_routes() is False


class TestRuntimePluginRouteMiddleware:
    def test_no_routes_bypasses_to_original_chain(self):
        called = []

        def get_response(request):
            called.append(request.path)
            return HttpResponse("fallback")

        middleware = RuntimePluginRouteMiddleware(get_response)
        response = middleware(_auth(rf.get("/api/acme/items/1")))
        assert response.content == b"fallback"
        assert called == ["/api/acme/items/1"]

    def test_hit_plain_handler_returns_json_response(self):
        called = []
        get_runtime_route_registry().register(
            r"^/api/acme/items/(?P<pk>[^/]+)$",
            _item_handler,
            methods=("GET",),
            package_id="acme",
        )
        middleware = RuntimePluginRouteMiddleware(lambda request: called.append(request) or HttpResponse("fallback"))
        request = _auth(rf.get("/api/acme/items/42"))
        response = middleware(request)
        assert response.status_code == 200
        assert json.loads(response.content) == {"pk": "42", "method": "GET"}
        assert called == []
        assert request.path == "/api/acme/items/42"

    def test_method_mismatch_and_path_miss_fall_through(self):
        called = []
        get_runtime_route_registry().register(
            r"^/api/acme/items/(?P<pk>[^/]+)$", _item_handler, methods=("POST",), package_id="acme"
        )
        middleware = RuntimePluginRouteMiddleware(lambda request: called.append(request.path) or HttpResponse("ok"))
        assert middleware(_auth(rf.get("/api/acme/items/1"))).content == b"ok"
        assert middleware(_auth(rf.post("/api/other"))).content == b"ok"
        assert called == ["/api/acme/items/1", "/api/other"]

    def test_hit_drf_apiview_class_and_as_view(self):
        registry = get_runtime_route_registry()
        registry.register(r"^/api/acme/view/(?P<pk>\d+)$", EchoAPIView, methods=("GET",), package_id="acme")
        registry.register(r"^/api/acme/asview/(?P<pk>\d+)$", EchoAPIView.as_view(), methods=("GET",), package_id="acme")
        middleware = RuntimePluginRouteMiddleware(lambda request: HttpResponse("fallback"))

        response = middleware(_auth(rf.get("/api/acme/view/7")))
        assert response.status_code == 200
        assert json.loads(response.content) == {"pk": "7", "method": "GET"}

        as_view_response = middleware(_auth(rf.get("/api/acme/asview/8")))
        assert as_view_response.status_code == 200
        assert json.loads(as_view_response.content) == {"pk": "8", "method": "GET"}

    def test_handler_must_return_http_response(self):
        get_runtime_route_registry().register(r"^/api/acme/bad$", lambda request: {"ok": True}, package_id="acme")
        middleware = RuntimePluginRouteMiddleware(lambda request: HttpResponse("fallback"))
        with pytest.raises(TypeError, match="HttpResponse"):
            middleware(_auth(rf.get("/api/acme/bad")))

    def test_handler_exception_is_not_swallowed(self):
        def broken(request):
            raise RuntimeError("handler boom")

        get_runtime_route_registry().register(r"^/api/acme/broken$", broken, package_id="acme")
        middleware = RuntimePluginRouteMiddleware(lambda request: HttpResponse("fallback"))
        with pytest.raises(RuntimeError, match="handler boom"):
            middleware(_auth(rf.get("/api/acme/broken")))

    def test_unauthenticated_request_returns_401(self):
        called = []
        get_runtime_route_registry().register(
            r"^/api/xadmin-ext/acme/items$", _item_handler, methods=("GET",), package_id="acme"
        )
        middleware = RuntimePluginRouteMiddleware(lambda request: called.append(request) or HttpResponse("fallback"))
        response = middleware(rf.get("/api/xadmin-ext/acme/items"))
        assert response.status_code == 401
        assert json.loads(response.content) == {"code": 1001, "detail": "未登录或登录已过期", "data": None}
        assert called == []

        anonymous = rf.get("/api/xadmin-ext/acme/items")
        anonymous.user = type("Anonymous", (), {"is_authenticated": False})()
        anonymous_response = middleware(anonymous)
        assert anonymous_response.status_code == 401
        assert called == []

    def test_unauthenticated_async_request_returns_401(self):
        async def async_get_response(request):
            return HttpResponse("async-fallback")

        get_runtime_route_registry().register(
            r"^/api/xadmin-ext/acme/items$", _item_handler, methods=("GET",), package_id="acme"
        )
        middleware = RuntimePluginRouteMiddleware(async_get_response)
        response = asyncio.run(middleware(rf.get("/api/xadmin-ext/acme/items")))
        assert response.status_code == 401
        assert json.loads(response.content)["code"] == 1001

    def test_async_chain_dispatches_route_and_bypasses_when_miss(self):
        async def async_get_response(request):
            return HttpResponse("async-fallback")

        get_runtime_route_registry().register(
            r"^/api/acme/items/(?P<pk>[^/]+)$", _item_handler, methods=("GET",), package_id="acme"
        )
        middleware = RuntimePluginRouteMiddleware(async_get_response)
        response = asyncio.run(middleware(_auth(rf.get("/api/acme/items/9"))))
        assert response.status_code == 200
        assert json.loads(response.content) == {"pk": "9", "method": "GET"}
        missed = asyncio.run(middleware(_auth(rf.get("/api/other"))))
        assert missed.content == b"async-fallback"


class TestPluginContextRuntimeRoutes:
    def test_register_route_requires_permission(self):
        context = create_plugin_context(_manifest())
        with pytest.raises(PluginPermissionError) as exc_info:
            context.register_route(r"^/api/acme/hello$", _item_handler)
        assert exc_info.value.code == "XADM-PKG-410"
        assert exc_info.value.permission == ROUTE_REGISTER
        assert get_runtime_route_registry().has_routes() is False
        assert context.registered["routes"] == 0

    def test_register_route_and_cleanup_revokes(self):
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        pattern = r"^/api/xadmin-ext/acme_routes/hello$"
        record = context.register_route(pattern, _item_handler, methods=("GET",), name="hello", metadata={"v": 1})
        assert record.package_id == "acme_routes"
        assert record.name == "hello"
        assert record.metadata == {"v": 1, "requires_auth": True}
        assert context.registered["routes"] == 1
        assert get_runtime_route_registry().match("/api/xadmin-ext/acme_routes/hello", "GET") is not None

        assert context.cleanup() == []
        assert get_runtime_route_registry().has_routes() is False
        assert get_runtime_route_registry().match("/api/xadmin-ext/acme_routes/hello", "GET") is None

    def test_register_route_rejects_non_reserved_prefix(self):
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        with pytest.raises(RuntimeRouteError, match="宿主保留前缀"):
            context.register_route(r"^/api/acme/hello$", _item_handler, methods=("GET",))
        with pytest.raises(RuntimeRouteError, match="宿主保留前缀"):
            context.register_route(r"^/api/xadmin-ext/other/hello$", _item_handler, methods=("GET",))
        assert get_runtime_route_registry().has_routes() is False
        assert context.registered["routes"] == 0

    @pytest.mark.parametrize(
        "pattern",
        [
            r"^/api/xadmin-ext/acme_routes/ping$|^/api/identity/user$",
            r"^/api/xadmin-ext/acme_routes/|/api/identity/user$",
            r"^/api/xadmin-ext/acme_routes/$|",
            r"^/api/xadmin-ext/acme_routes/|",
        ],
    )
    def test_register_route_rejects_top_level_alternation_bypass(self, pattern):
        """顶层交替的每个分支都必须锚定保留前缀，不能被首个分支的合法文本蒙混过关。"""

        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        with pytest.raises(RuntimeRouteError, match="宿主保留前缀"):
            context.register_route(pattern, _item_handler, methods=("GET",))
        assert context.registered["routes"] == 0
        assert get_runtime_route_registry().has_routes() is False

    def test_register_route_accepts_multi_path_patterns_under_reserved_prefix(self):
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        context.register_route(
            r"^/api/xadmin-ext/acme_routes/a$|^/api/xadmin-ext/acme_routes/b$", _item_handler, methods=("GET",)
        )
        context.register_route(r"^/api/xadmin-ext/acme_routes/(?:items|things)/[a|b]$", _item_handler, methods=("GET",))
        assert context.registered["routes"] == 2
        registry = get_runtime_route_registry()
        assert registry.match("/api/xadmin-ext/acme_routes/b", "GET") is not None
        assert registry.match("/api/xadmin-ext/acme_routes/items/a", "GET") is not None
        assert registry.match("/api/identity/user", "GET") is None

    @pytest.mark.parametrize(
        "pattern",
        [
            r"^/api/xadmin-ext/acme_routes/(?#()x|.*",
            "^/api/xadmin-ext/acme_routes/x(?x: # (\n)|.*",
            "(?x)^/api/xadmin-ext/acme_routes/x # (\n|.*",
            r"^/api/xadmin-ext/acme_routes/[](|.*]|.*",
            r"^/api/xadmin-ext/acme_routes/(a)(?(1)x|.*)",
        ],
    )
    def test_register_route_rejects_regex_parser_syntax_bypasses(self, pattern):
        """注释 / 内联 verbose / 字符类首 ] / 条件分组都不能让括号扫描误判顶层分支。"""

        assert pattern_has_reserved_prefix(pattern, "/api/xadmin-ext/acme_routes/") is False
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        with pytest.raises(RuntimeRouteError):
            context.register_route(pattern, _item_handler, methods=("GET",))
        assert context.registered["routes"] == 0
        assert get_runtime_route_registry().has_routes() is False

    def test_public_route_requires_manifest_declaration(self):
        pattern = r"^/api/xadmin-ext/acme_routes/public$"
        undeclared = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        with pytest.raises(RuntimeRouteError, match="publicRoutes"):
            undeclared.register_route(pattern, _item_handler, methods=("GET",), metadata={"public": True})
        assert get_runtime_route_registry().has_routes() is False
        assert undeclared.registered["routes"] == 0

        runtime = RuntimeDeclaration(public_routes=(r"^/api/xadmin-ext/acme_routes/other$",))
        mismatched = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,), runtime=runtime))
        with pytest.raises(RuntimeRouteError, match="publicRoutes"):
            mismatched.register_route(pattern, _item_handler, methods=("GET",), metadata={"public": True})
        assert get_runtime_route_registry().has_routes() is False

    def test_declared_public_route_registers_without_auth(self):
        pattern = r"^/api/xadmin-ext/acme_routes/public$"
        runtime = RuntimeDeclaration(public_routes=(pattern,))
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,), runtime=runtime))
        record = context.register_route(pattern, _item_handler, methods=("GET",), metadata={"public": True})
        assert record.metadata == {"public": True, "requires_auth": False}
        assert context.registered["routes"] == 1
        assert get_runtime_route_registry().match("/api/xadmin-ext/acme_routes/public", "GET") is not None
        assert context.cleanup() == []
        assert get_runtime_route_registry().has_routes() is False

    def test_register_route_preserves_permission_metadata(self):
        pattern = r"^/api/xadmin-ext/acme_routes/secret$"
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        record = context.register_route(
            pattern, _item_handler, methods=("GET",), metadata={"permission": "view:SystemCodeGen"}
        )
        assert record.metadata == {"permission": "view:SystemCodeGen", "requires_auth": True}

    @pytest.mark.parametrize(
        "metadata",
        [
            {"public": "yes"},
            {"public": 1},
            {"permission": ""},
            {"permission": "   "},
            {"permission": 123},
        ],
    )
    def test_register_route_rejects_invalid_auth_metadata(self, metadata):
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,)))
        with pytest.raises(RuntimeRouteError):
            context.register_route(r"^/api/xadmin-ext/acme_routes/bad$", _item_handler, metadata=metadata)
        assert get_runtime_route_registry().has_routes() is False
        assert context.registered["routes"] == 0

    def test_describe_runtime_routes_snapshot(self):
        public_pattern = r"^/api/xadmin-ext/acme_routes/public$"
        secret_pattern = r"^/api/xadmin-ext/acme_routes/secret$"
        runtime = RuntimeDeclaration(public_routes=(public_pattern,))
        context = create_plugin_context(_manifest(permissions=(ROUTE_REGISTER,), runtime=runtime))
        context.register_route(
            public_pattern, _item_handler, methods=("GET",), name="public", metadata={"public": True}
        )
        context.register_route(
            secret_pattern,
            _item_handler,
            methods=("POST",),
            name="secret",
            metadata={"permission": "view:SystemCodeGen"},
        )
        described = describe_runtime_routes()
        assert described == [
            {
                "pattern": public_pattern,
                "methods": ["GET"],
                "package_id": "acme_routes",
                "name": "public",
                "requires_auth": False,
                "public": True,
                "permission": "",
                "metadata": {"public": True, "requires_auth": False},
            },
            {
                "pattern": secret_pattern,
                "methods": ["POST"],
                "package_id": "acme_routes",
                "name": "secret",
                "requires_auth": True,
                "public": False,
                "permission": "view:SystemCodeGen",
                "metadata": {"permission": "view:SystemCodeGen", "requires_auth": True},
            },
        ]
        described[0]["metadata"]["public"] = False
        assert describe_runtime_routes()[0]["metadata"]["public"] is True

    def test_cleanup_does_not_drop_replaced_route(self):
        first = create_plugin_context(_manifest("acme_first", permissions=(ROUTE_REGISTER,)))
        second = create_plugin_context(_manifest("acme_first", permissions=(ROUTE_REGISTER,)))
        pattern = r"^/api/xadmin-ext/acme_first/hello$"
        first.register_route(pattern, _item_handler, methods=("GET",))
        replaced = second.register_route(
            pattern, lambda request: HttpResponse("second"), methods=("GET",), replace=True
        )
        assert first.cleanup() == []
        match = get_runtime_route_registry().match("/api/xadmin-ext/acme_first/hello", "GET")
        assert match is not None
        assert match.route is replaced
        assert second.cleanup() == []
        assert get_runtime_route_registry().has_routes() is False

    def test_register_menu_requires_permission(self):
        context = create_plugin_context(_manifest())
        with pytest.raises(PluginPermissionError) as exc_info:
            context.register_menu(_menu_node())
        assert exc_info.value.code == "XADM-PKG-410"
        with pytest.raises(PluginPermissionError):
            context.register_menu_provider(lambda user, context=None: [])
        report = get_extension_hub().call(MENU_PROVIDER_POINT, SimpleNamespace(username="alice"))
        assert report.results == ()

    def test_register_menu_and_cleanup(self):
        user = SimpleNamespace(username="alice")
        context = _menu_context()
        node = _menu_node()
        cid = context.register_menu(node)
        assert cid == "acme_routes.menu"
        assert context.extensions.get(MENU_PROVIDER_POINT, cid) is not None

        report = get_extension_hub().call(MENU_PROVIDER_POINT, user)
        assert list(report.results) == [[node]]
        report.results[0][0]["meta"]["title"] = "mutated"
        second = get_extension_hub().call(MENU_PROVIDER_POINT, user)
        assert second.results[0][0]["meta"]["title"] == "acme-page"

        assert context.cleanup() == []
        assert get_extension_hub().call(MENU_PROVIDER_POINT, user).results == ()

    def test_multiple_menu_contributions_have_unique_ids(self):
        context = _menu_context()
        first = context.register_menu(_menu_node("page-a", "/a"))
        second = context.register_menu([_menu_node("page-b", "/b"), _menu_node("page-c", "/c")])
        explicit = context.register_menu(_menu_node("page-d", "/d"), contribution_id="acme.custom")
        assert first == "acme_routes.menu"
        assert second == "acme_routes.menu.1"
        assert explicit == "acme.custom"
        assert len({first, second, explicit}) == 3

        report = get_extension_hub().call(MENU_PROVIDER_POINT, SimpleNamespace(username="alice"))
        assert [len(result) for result in report.results] == [1, 2, 1]
        assert context.cleanup() == []
        assert get_extension_hub().call(MENU_PROVIDER_POINT, SimpleNamespace(username="alice")).results == ()

    def test_register_menu_provider_dynamic(self):
        def provider(user, context=None):
            return [_menu_node("dynamic", f"/dynamic/{user.username}")]

        context = _menu_context()
        cid = context.register_menu_provider(provider, priority=3)
        assert cid == "acme_routes.menu"
        report = get_extension_hub().call(MENU_PROVIDER_POINT, SimpleNamespace(username="bob"))
        assert list(report.results) == [[_menu_node("dynamic", "/dynamic/bob")]]
        assert context.cleanup() == []
        assert get_extension_hub().call(MENU_PROVIDER_POINT, SimpleNamespace(username="bob")).results == ()

    @pytest.mark.parametrize(
        "menu_or_menus",
        [
            {"path": "", "meta": {}},
            {"path": "/acme", "meta": "not-mapping"},
            {"meta": {"title": "missing-path"}},
            [],
            ["not-mapping"],
            "not-mapping",
        ],
    )
    def test_invalid_menu_nodes_raise(self, menu_or_menus):
        context = _menu_context()
        with pytest.raises(RuntimeRouteError):
            context.register_menu(menu_or_menus)
        assert context.registered["extensions"] == 0

    @pytest.mark.parametrize(
        "menu_or_menus",
        [
            {"name": "bad-scheme", "path": "/http://evil.example", "meta": {}},
            {"name": "double-slash", "path": "//evil/path", "meta": {}},
            {"name": "relative", "path": "acme/page", "meta": {}},
            {"name": "backslash", "path": "/acme\\page", "meta": {}},
            {"name": "control", "path": "/acme/\npage", "meta": {}},
            {"name": "query", "path": "/acme/page?x=1", "meta": {}},
            {"name": "fragment", "path": "/acme/page#top", "meta": {}},
            {"name": "traversal", "path": "/acme/../secret", "meta": {}},
            {"name": "encoded-traversal", "path": "/acme/%2e%2e/secret", "meta": {}},
            {"name": "bad-component", "path": "/acme/page", "component": "<script>", "meta": {}},
            {"name": "traversal-component", "path": "/acme/page", "component": "/acme/../page", "meta": {}},
            {"name": "unknown-field", "path": "/acme/page", "meta": {}, "evil": True},
            {"name": "bad-meta", "path": "/acme/page", "meta": {"bad": object()}},
        ],
    )
    def test_illegal_menu_nodes_are_rejected(self, menu_or_menus):
        context = _menu_context()
        with pytest.raises(RuntimeRouteError):
            context.register_menu(menu_or_menus)
        assert context.registered["extensions"] == 0

    def test_too_deep_menu_nodes_are_rejected(self):
        node = _menu_node("leaf", "/leaf")
        for index in range(9):
            node = {"name": f"level-{index}", "path": f"/level-{index}", "meta": {}, "children": [node]}
        context = _menu_context()
        with pytest.raises(RuntimeRouteError, match="深度"):
            context.register_menu(node)
        assert context.registered["extensions"] == 0

    def test_register_menu_requires_host_opt_in_for_third_party(self):
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)))
        with pytest.raises(PluginPermissionError) as exc_info:
            context.register_menu(_menu_node())
        assert exc_info.value.code == "XADM-PKG-410"
        assert context.extensions.list_contributions(MENU_PROVIDER_POINT) == []
        with pytest.raises(PluginPermissionError):
            context.register_menu_provider(lambda user, context=None: [])
        assert context.registered["extensions"] == 0
        assert context.cleanup() == []

    def test_register_menu_host_opt_in_modes(self, monkeypatch):
        env_context = create_plugin_context(_manifest("acme_env", permissions=(EXTENSION_REGISTER,)))
        monkeypatch.setenv("XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS", MENU_PROVIDER_POINT)
        assert env_context.register_menu(_menu_node())
        assert env_context.cleanup() == []
        monkeypatch.delenv("XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS")

        builtin_context = create_plugin_context(
            _manifest("acme_builtin", permissions=(EXTENSION_REGISTER,)),
            policy=PermissionPolicy(trust_resolver=TrustResolver(official_ids={"acme_builtin"})),
        )
        assert builtin_context.register_menu(_menu_node())
        assert builtin_context.cleanup() == []

    def test_denied_menu_registration_does_not_mutate_custom_registry(self):
        registry = ExtensionPointRegistry()
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)), registry=registry)
        with pytest.raises(PluginPermissionError):
            context.register_menu(_menu_node())
        assert registry.get(MENU_PROVIDER_POINT) is None
        assert registry.list_points() == []
        assert context.cleanup() == []

    def test_register_menu_restores_standard_point_on_custom_registry(self):
        registry = ExtensionPointRegistry()
        context = _menu_context(registry=registry)
        cid = context.register_menu(_menu_node())
        assert registry.get(MENU_PROVIDER_POINT) is not None
        assert registry.get(MENU_PROVIDER_POINT, cid) is not None
        assert context.cleanup() == []
        assert registry.get(MENU_PROVIDER_POINT, cid) is None
