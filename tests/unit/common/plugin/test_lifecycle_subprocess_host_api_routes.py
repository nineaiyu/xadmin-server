# -*- coding: utf-8 -*-
"""subprocess 宿主 API 的菜单 / 路由注册与代理视图测试。"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.http import HttpResponse
from django.test import RequestFactory
from rest_framework.test import force_authenticate

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.package import PackageManifest, RuntimeDeclaration, SandboxDeclaration
from common.core.plugin import lifecycle_worker_server
from common.core.plugin.container import reset_container
from common.core.plugin.context import create_plugin_context
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.lifecycle import (
    PluginRuntimeManager,
    PluginState,
    reset_plugin_manager,
)
from common.core.plugin.lifecycle_host_api import build_host_call_handler
from common.core.plugin.lifecycle_host_protocol import build_host_call_response
from common.core.plugin.lifecycle_models import PluginDescriptor, PluginRecord, PluginStatus
from common.core.plugin.lifecycle_subprocess import stop_record_worker
from common.core.plugin.lifecycle_worker import PersistentPluginWorker, PersistentWorkerError
from common.core.plugin.permissions import (
    EXTENSION_REGISTER,
    ROUTE_REGISTER,
    PermissionPolicy,
    reset_permission_audit_hooks,
)
from common.core.plugin.routes import get_runtime_route_registry, reset_runtime_routes
from common.core.plugin.sandbox import reset_sandbox_manager
from common.core.plugin.standard_points import MENU_PROVIDER_POINT
from server.middleware import RuntimePluginRouteMiddleware
from tests.unit.common.plugin._runtime_plugin_fixtures import write_manifest, write_plugin_source

rf = RequestFactory()
_MANAGERS: list[PluginRuntimeManager] = []


class _AuthUser:
    id = 7
    username = "alice"
    is_authenticated = True
    is_superuser = False
    is_staff = True


_AUTH_USER = _AuthUser()


def _auth(request):
    force_authenticate(request, user=_AUTH_USER)
    return request


def _auth_superuser(request):
    user = SimpleNamespace(id=1, username="root", is_authenticated=True, is_superuser=True, is_staff=True)
    force_authenticate(request, user=user)
    return request


@pytest.fixture(autouse=True)
def _clean_globals():
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_runtime_routes()
    reset_plugin_manager()
    yield
    for manager in _MANAGERS:
        for record in manager._records.values():  # noqa: SLF001 测试收尾显式停止持久 worker
            stop_record_worker(record, drop=True)
    _MANAGERS.clear()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_runtime_routes()
    reset_plugin_manager()


def _manifest(
    package_id: str = "acme_host_routes",
    *,
    permissions: tuple[str, ...] = (),
    public_routes: tuple[str, ...] = (),
) -> PackageManifest:
    return PackageManifest(
        id=package_id,
        name="Acme Host Routes",
        version="1.0.0",
        kind="third-party",
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(mode="subprocess"),
        runtime=RuntimeDeclaration(public_routes=tuple(public_routes)),
        root=Path(),
    )


class _FakeWorker(PersistentPluginWorker):
    """持久 worker 替身：不启动子进程，记录 invoke 入参并返回预置响应。"""

    def __init__(self, responder: Any) -> None:
        self.responder = responder
        self.calls: list[tuple[str, list[Any], dict[str, Any]]] = []
        self.handler: Any = None

    @property
    def alive(self) -> bool:
        return True

    def set_host_call_handler(self, handler: Any) -> None:
        self.handler = handler

    def invoke(
        self,
        function: str,
        args: Any = None,
        kwargs: Any = None,
    ) -> Any:
        call_args = list(args or [])
        call_kwargs = dict(kwargs or {})
        self.calls.append((function, call_args, call_kwargs))
        if isinstance(self.responder, BaseException):
            raise self.responder
        if callable(self.responder):
            return self.responder(function, call_args, call_kwargs)
        return self.responder


def _record(
    package_id: str = "acme_host_routes",
    *,
    permissions: tuple[str, ...] = (),
    worker: Any = None,
    policy: Any = None,
    public_routes: tuple[str, ...] = (),
) -> tuple[PluginRecord, Any]:
    manifest = _manifest(package_id, permissions=permissions, public_routes=public_routes)
    descriptor = PluginDescriptor(package_id=package_id, version="1.0.0", path=Path("."), manifest=manifest)
    context = create_plugin_context(manifest, policy=policy)
    record = PluginRecord(
        descriptor=descriptor,
        status=PluginStatus(package_id=package_id, version="1.0.0"),
        context=context,
        worker=worker,
    )
    return record, context


def _host_call(host_handler: Any, method: str, **params: Any) -> dict[str, Any]:
    return build_host_call_response(host_handler, {"id": 1, "method": method, "params": params})


def _middleware() -> RuntimePluginRouteMiddleware:
    return RuntimePluginRouteMiddleware(lambda request: HttpResponse("fallback"))


def _menu_node(name: str = "acme-page", path: str = "/acme/page") -> dict[str, Any]:
    return {"name": name, "path": path, "meta": {"title": name}}


def test_worker_host_module_register_methods_send_host_call(monkeypatch):
    lifecycle_worker_server._install_host_module()  # noqa: SLF001 测试核验注入模块暴露的方法
    host = sys.modules["xadmin_host"]
    assert callable(host.register_menu)
    assert callable(host.register_route)

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_host_call(method: str, params: dict[str, Any] | None = None) -> Any:
        calls.append((method, dict(params or {})))
        return {"method": method}

    monkeypatch.setattr(lifecycle_worker_server, "_host_call", fake_host_call)
    try:
        node = _menu_node()
        assert host.register_menu(node, contribution_id="acme.menu", priority=2, replace=True) == {
            "method": "register_menu"
        }
        assert calls[-1] == (
            "register_menu",
            {"menus": node, "contribution_id": "acme.menu", "priority": 2, "replace": True},
        )

        assert host.register_route(
            r"^/api/acme/(?P<pk>\d+)$",
            "item_view",
            methods=["get"],
            name="item",
            metadata={"v": 1},
            replace=False,
        ) == {"method": "register_route"}
        assert calls[-1] == (
            "register_route",
            {
                "pattern": r"^/api/acme/(?P<pk>\d+)$",
                "handler": "item_view",
                "methods": ["get"],
                "name": "item",
                "metadata": {"v": 1},
                "replace": False,
            },
        )
    finally:
        sys.modules.pop("xadmin_host", None)


def test_worker_host_module_register_methods_validate_arguments(monkeypatch):
    lifecycle_worker_server._install_host_module()  # noqa: SLF001 测试核验注入模块参数校验
    host = sys.modules["xadmin_host"]
    called: list[str] = []
    monkeypatch.setattr(lifecycle_worker_server, "_host_call", lambda method, params=None: called.append(method))
    try:
        with pytest.raises(ValueError, match="menus"):
            host.register_menu("not-object")
        with pytest.raises(ValueError, match="contribution_id"):
            host.register_menu(_menu_node(), contribution_id="")
        with pytest.raises(ValueError, match="pattern"):
            host.register_route("", "item_view")
        with pytest.raises(ValueError, match="handler"):
            host.register_route(r"^/api/acme/x$", "  ")
        assert called == []
    finally:
        sys.modules.pop("xadmin_host", None)


def test_host_handler_register_menu_registers_and_cleanup_revokes():
    record, context = _record(permissions=(EXTENSION_REGISTER,), policy=PermissionPolicy(dev_mode=True))
    handler = build_host_call_handler(record, context)
    node = _menu_node()
    user = SimpleNamespace(username="alice")

    response = _host_call(handler, "register_menu", menus=node)
    assert response["ok"] is True
    assert response["value"] == {"contribution_id": "acme_host_routes.menu"}
    assert context.registered["extensions"] == 1
    report = get_extension_hub().call(MENU_PROVIDER_POINT, user)
    assert list(report.results) == [[node]]

    second = _host_call(
        handler,
        "register_menu",
        menus=[_menu_node("page-b", "/b"), _menu_node("page-c", "/c")],
        contribution_id="acme.custom",
        priority=3,
    )
    assert second["ok"] is True
    assert second["value"] == {"contribution_id": "acme.custom"}
    report = get_extension_hub().call(MENU_PROVIDER_POINT, user)
    assert sorted(len(result) for result in report.results) == [1, 2]

    assert context.cleanup() == []
    assert get_extension_hub().call(MENU_PROVIDER_POINT, user).results == ()


def test_host_handler_register_menu_permission_denied():
    record, context = _record(permissions=())
    handler = build_host_call_handler(record, context)
    response = _host_call(handler, "register_menu", menus=_menu_node())
    assert response["ok"] is False
    assert response["errorType"] == "PluginPermissionError"
    assert "XADM-PKG-410" in response["error"]
    assert "extension.register" in response["error"]
    assert get_extension_hub().call(MENU_PROVIDER_POINT, SimpleNamespace(username="alice")).results == ()


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"menus": "not-object"},
        {"menus": 123},
        {"menus": []},
        {"menus": _menu_node(), "contribution_id": ""},
        {"menus": _menu_node(), "contribution_id": 7},
        {"menus": _menu_node(), "priority": True},
        {"menus": _menu_node(), "priority": "1"},
        {"menus": _menu_node(), "replace": "yes"},
    ],
)
def test_host_handler_register_menu_invalid_params(params):
    record, context = _record(permissions=(EXTENSION_REGISTER,), policy=PermissionPolicy(dev_mode=True))
    handler = build_host_call_handler(record, context)
    response = build_host_call_response(handler, {"id": 1, "method": "register_menu", "params": params})
    assert response["ok"] is False
    assert response["errorType"] in {"ValueError", "RuntimeRouteError"}
    assert context.registered["extensions"] == 0


def test_host_handler_register_route_registers_proxy_and_cleanup_revokes():
    worker = _FakeWorker(lambda function, args, kwargs: {"status": 200, "body": {"ok": True}})
    record, context = _record(permissions=(ROUTE_REGISTER,), worker=worker)
    handler = build_host_call_handler(record, context)
    pattern = r"^/api/xadmin-ext/acme_host_routes/items/(?P<pk>[^/]+)$"

    response = _host_call(
        handler,
        "register_route",
        pattern=pattern,
        handler="item_view",
        methods=["get"],
        name="item-detail",
        metadata={"source": "unit"},
    )
    assert response["ok"] is True
    assert response["value"] == {
        "pattern": pattern,
        "methods": ["GET"],
        "package": "acme_host_routes",
        "name": "item-detail",
        "metadata": {"source": "unit", "requires_auth": True},
    }

    registry = get_runtime_route_registry()
    match = registry.match("/api/xadmin-ext/acme_host_routes/items/42", "GET")
    assert match is not None
    assert match.route.package_id == "acme_host_routes"
    assert match.route.name == "item-detail"
    assert match.route.methods == ("GET",)
    assert match.route.metadata == {"source": "unit", "requires_auth": True}
    assert match.kwargs == {"pk": "42"}
    assert registry.match("/api/xadmin-ext/acme_host_routes/items/42", "POST") is None

    request = _auth(rf.get("/api/xadmin-ext/acme_host_routes/items/42"))
    result = _middleware()(request)
    assert result.status_code == 200
    assert json.loads(result.content) == {"ok": True}
    function, args, kwargs = worker.calls[-1]
    assert function == "item_view"
    assert kwargs == {}
    payload = args[0]
    assert payload["method"] == "GET"
    assert payload["path"] == "/api/xadmin-ext/acme_host_routes/items/42"
    assert payload["path_params"] == {"pk": "42"}

    assert context.cleanup() == []
    assert registry.has_routes() is False
    assert registry.match("/api/xadmin-ext/acme_host_routes/items/42", "GET") is None


def test_host_handler_register_route_rejects_non_reserved_prefix():
    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker({}))
    handler = build_host_call_handler(record, context)
    response = _host_call(handler, "register_route", pattern=r"^/api/acme/x$", handler="x_view")
    assert response["ok"] is False
    assert response["errorType"] == "RuntimeRouteError"
    assert "宿主保留前缀" in response["error"]
    assert get_runtime_route_registry().has_routes() is False


def test_host_handler_register_route_permission_denied():
    record, context = _record(permissions=())
    handler = build_host_call_handler(record, context)
    response = _host_call(handler, "register_route", pattern=r"^/api/acme/x$", handler="x_view")
    assert response["ok"] is False
    assert response["errorType"] == "PluginPermissionError"
    assert "XADM-PKG-410" in response["error"]
    assert "route.register" in response["error"]
    assert get_runtime_route_registry().has_routes() is False


@pytest.mark.parametrize(
    "params",
    [
        {"handler": "view"},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$"},
        {"pattern": "", "handler": "view"},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": 1},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": "view", "methods": "GET"},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": "view", "methods": [1]},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": "view", "methods": []},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": "view", "name": 1},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": "view", "metadata": ["bad"]},
        {"pattern": r"^/api/xadmin-ext/acme_host_routes/x$", "handler": "view", "replace": "yes"},
        {"pattern": "(", "handler": "view"},
    ],
)
def test_host_handler_register_route_invalid_params(params):
    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker({}))
    handler = build_host_call_handler(record, context)
    response = build_host_call_response(handler, {"id": 1, "method": "register_route", "params": params})
    assert response["ok"] is False
    assert response["errorType"] in {"ValueError", "RuntimeRouteError", "RuntimeRouteTypeError"}
    assert get_runtime_route_registry().has_routes() is False


def test_host_handler_register_route_replace_and_cleanup_keeps_replacement():
    first_record, first_context = _record(
        "acme_first", permissions=(ROUTE_REGISTER,), worker=_FakeWorker(lambda f, a, k: {"body": "first"})
    )
    second_record, second_context = _record(
        "acme_first", permissions=(ROUTE_REGISTER,), worker=_FakeWorker(lambda f, a, k: {"body": "second"})
    )
    first_handler = build_host_call_handler(first_record, first_context)
    second_handler = build_host_call_handler(second_record, second_context)
    pattern = r"^/api/xadmin-ext/acme_first/replace$"

    assert _host_call(first_handler, "register_route", pattern=pattern, handler="view", methods=["GET"])["ok"] is True
    conflict = _host_call(second_handler, "register_route", pattern=pattern, handler="view", methods=["GET"])
    assert conflict["ok"] is False
    assert "路由冲突" in conflict["error"]

    replaced = _host_call(
        second_handler, "register_route", pattern=pattern, handler="view", methods=["GET"], replace=True
    )
    assert replaced["ok"] is True
    assert first_context.cleanup() == []
    match = get_runtime_route_registry().match("/api/xadmin-ext/acme_first/replace", "GET")
    assert match is not None
    assert match.route.package_id == "acme_first"

    response = _middleware()(_auth(rf.get("/api/xadmin-ext/acme_first/replace")))
    assert response.content == b"second"
    assert second_context.cleanup() == []
    assert get_runtime_route_registry().has_routes() is False


def test_route_proxy_json_body_headers_and_hop_by_hop_filtering():
    worker = _FakeWorker(
        lambda function, args, kwargs: {
            "status": 201,
            "body": {"echo": True},
            "headers": {
                "X-Plugin": 42,
                "Content-Length": "999",
                "Transfer-Encoding": "chunked",
                "Connection": "keep-alive",
            },
        }
    )
    record, context = _record(permissions=(ROUTE_REGISTER,), worker=worker)
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=r"^/api/xadmin-ext/acme_host_routes/json$",
            handler="view",
            methods=["GET"],
        )["ok"]
        is True
    )

    response = _middleware()(_auth(rf.get("/api/xadmin-ext/acme_host_routes/json")))
    assert response.status_code == 201
    assert response["Content-Type"].startswith("application/json")
    assert response["X-Plugin"] == "42"
    assert response.get("Content-Length") != "999"
    assert "Transfer-Encoding" not in response
    assert "Connection" not in response
    assert json.loads(response.content) == {"echo": True}
    context.cleanup()


def test_route_proxy_list_text_empty_and_custom_content_type():
    prefix = "/api/xadmin-ext/acme_host_routes"

    def responder(function: str, args: list[Any], kwargs: dict[str, Any]) -> dict[str, Any]:
        path = args[0]["path"]
        if path == f"{prefix}/list":
            return {"body": [1, 2]}
        if path == f"{prefix}/text":
            return {"body": "hello"}
        if path == f"{prefix}/empty":
            return {"status": 204, "body": None}
        if path == f"{prefix}/html":
            return {"status": 202, "body": "<p>ok</p>", "content_type": "text/html; charset=utf-8"}
        if path == f"{prefix}/binary":
            return {
                "body": base64.b64encode(b"\x00\x01binary").decode("ascii"),
                "body_encoding": "base64",
                "content_type": "application/octet-stream",
            }
        raise AssertionError(path)

    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker(responder))
    handler = build_host_call_handler(record, context)
    for name in ("list", "text", "empty", "html", "binary"):
        assert _host_call(handler, "register_route", pattern=rf"^{prefix}/{name}$", handler="view")["ok"] is True

    middleware = _middleware()
    list_response = middleware(_auth(rf.get(f"{prefix}/list")))
    assert list_response.status_code == 200
    assert json.loads(list_response.content) == [1, 2]

    text_response = middleware(_auth(rf.get(f"{prefix}/text")))
    assert text_response.status_code == 200
    assert text_response.content == b"hello"
    assert text_response["Content-Type"] == "text/plain; charset=utf-8"

    empty_response = middleware(_auth(rf.get(f"{prefix}/empty")))
    assert empty_response.status_code == 204
    assert empty_response.content == b""

    html_response = middleware(_auth(rf.get(f"{prefix}/html")))
    assert html_response.status_code == 202
    assert html_response.content == b"<p>ok</p>"
    assert html_response["Content-Type"] == "text/html; charset=utf-8"

    binary_response = middleware(_auth(rf.get(f"{prefix}/binary")))
    assert binary_response.status_code == 200
    assert binary_response.content == b"\x00\x01binary"
    assert binary_response["Content-Type"] == "application/octet-stream"
    context.cleanup()


def test_route_proxy_request_payload_serialization():
    captured: dict[str, Any] = {}
    prefix = "/api/xadmin-ext/acme_host_routes"

    def responder(function: str, args: list[Any], kwargs: dict[str, Any]) -> dict[str, Any]:
        captured.update(args[0])
        return {"body": "ok"}

    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker(responder))
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=rf"^{prefix}/items/(?P<pk>\d+)$",
            handler="item_view",
            methods=["POST"],
        )["ok"]
        is True
    )
    request = _auth(
        rf.post(
            f"{prefix}/items/7?tag=a&tag=b&q=1",
            data=json.dumps({"name": "x"}),
            content_type="application/json",
            HTTP_X_CUSTOM="yes",
            HTTP_X_REQUEST_ID="req-123",
            HTTP_ACCEPT_LANGUAGE="zh-CN",
            HTTP_COOKIE="sessionid=secret-cookie",
            HTTP_AUTHORIZATION="Bearer secret-token",
            HTTP_X_CSRFTOKEN="secret-csrf",
            HTTP_X_FORWARDED_FOR="10.0.0.1",
        )
    )
    response = _middleware()(request)
    assert response.content == b"ok"
    assert captured["method"] == "POST"
    assert captured["path"] == f"{prefix}/items/7"
    assert captured["query"] == {"tag": ["a", "b"], "q": ["1"]}
    # 请求头按默认白名单转发：仅非凭据元数据；凭据 / 代理头 / 未列出的自定义头不转发
    assert captured["headers"].get("X-Request-Id") == "req-123"
    assert captured["headers"].get("Accept-Language") == "zh-CN"
    for forbidden in ("X-Custom", "Cookie", "Authorization", "X-CSRFToken", "X-Forwarded-For"):
        assert forbidden not in captured["headers"], forbidden
    assert "secret-cookie" not in json.dumps(captured["headers"])
    assert "secret-token" not in json.dumps(captured["headers"])
    assert captured["content_type"] == "application/json"
    assert captured["body"] == '{"name": "x"}'
    assert "body_encoding" not in captured
    assert captured["path_params"] == {"pk": "7"}
    assert captured["user"] == {
        "id": 7,
        "username": "alice",
        "is_superuser": False,
        "is_staff": True,
        "is_authenticated": True,
    }
    assert captured["granted_permission"] is None
    context.cleanup()


def test_route_proxy_binary_request_body_uses_base64():
    captured: dict[str, Any] = {}

    def responder(function: str, args: list[Any], kwargs: dict[str, Any]) -> dict[str, Any]:
        captured.update(args[0])
        return {"body": "ok"}

    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker(responder))
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=r"^/api/xadmin-ext/acme_host_routes/raw$",
            handler="view",
        )["ok"]
        is True
    )
    request = _auth(
        rf.post("/api/xadmin-ext/acme_host_routes/raw", data=b"\xff\xfe\x00", content_type="application/octet-stream")
    )
    response = _middleware()(request)
    assert response.content == b"ok"
    assert captured["body_encoding"] == "base64"
    assert base64.b64decode(captured["body"]) == b"\xff\xfe\x00"
    assert captured["content_type"] == "application/octet-stream"
    context.cleanup()


def test_route_proxy_forwards_granted_permission_and_rejects_anonymous_user(tmp_path):
    captured: dict[str, Any] = {}
    prefix = "/api/xadmin-ext/acme_host_routes"

    def responder(function: str, args: list[Any], kwargs: dict[str, Any]) -> dict[str, Any]:
        captured.update(args[0])
        return {"body": "ok"}

    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker(responder))
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=rf"^{prefix}/secured$",
            handler="secured_view",
            methods=["GET"],
            metadata={"permission": "acme:secure_run"},
        )["ok"]
        is True
    )
    response = _middleware()(_auth_superuser(rf.get(f"{prefix}/secured")))
    assert response.status_code == 200
    assert captured["granted_permission"] == "acme:secure_run"
    assert captured["user"] == {
        "id": 1,
        "username": "root",
        "is_superuser": True,
        "is_staff": True,
        "is_authenticated": True,
    }
    context.cleanup()

    # 公开路由跳过认证：payload 的 user / granted_permission 为 None
    captured.clear()
    public_pattern = rf"^{prefix}/public$"
    record, context = _record(
        permissions=(ROUTE_REGISTER,),
        worker=_FakeWorker(responder),
        public_routes=(public_pattern,),
    )
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=public_pattern,
            handler="public_view",
            methods=["GET"],
            metadata={"public": True, "requires_auth": False, "permission": "acme:ignored"},
        )["ok"]
        is True
    )
    public_request = rf.get(f"{prefix}/public")
    response = _middleware()(public_request)
    assert response.status_code == 200
    assert captured["user"] is None
    assert captured["granted_permission"] is None
    context.cleanup()


def _raise(exc: BaseException) -> Any:
    def responder(function: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        raise exc

    return responder


@pytest.mark.parametrize(
    "responder",
    [
        _raise(RuntimeError("worker boom")),
        _raise(PersistentWorkerError("worker dead")),
        lambda f, a, k: "not-a-dict",
        lambda f, a, k: {"status": 99, "body": "x"},
        lambda f, a, k: {"status": "200"},
        lambda f, a, k: {"body": 123},
        lambda f, a, k: {"body": "%%%notbase64", "body_encoding": "base64"},
        lambda f, a, k: {"body": "x", "body_encoding": "hex"},
        lambda f, a, k: {"body": "x", "headers": ["bad"]},
        lambda f, a, k: {"body": "x", "headers": {"X-Bad": "a\nb"}},
        lambda f, a, k: {"body": "x", "content_type": 1},
    ],
)
def test_route_proxy_failures_return_502_json(responder):
    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker(responder))
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=r"^/api/xadmin-ext/acme_host_routes/broken$",
            handler="view",
        )["ok"]
        is True
    )

    response = _middleware()(_auth(rf.get("/api/xadmin-ext/acme_host_routes/broken")))
    assert response.status_code == 502
    payload = json.loads(response.content)
    assert payload["code"] == 1001
    assert "detail" in payload
    assert "worker boom" not in payload["detail"]
    assert "worker dead" not in payload["detail"]
    context.cleanup()


def test_route_proxy_worker_unavailable_returns_502_json():
    record, context = _record(permissions=(ROUTE_REGISTER,), worker=_FakeWorker({"body": "ok"}))
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=r"^/api/xadmin-ext/acme_host_routes/gone$",
            handler="view",
        )["ok"]
        is True
    )
    record.worker = None
    record.module_file = None  # 无入口文件，重拉失败 -> 明确错误并转 502

    response = _middleware()(_auth(rf.get("/api/xadmin-ext/acme_host_routes/gone")))
    assert response.status_code == 502
    assert json.loads(response.content)["code"] == 1001
    context.cleanup()


def test_route_proxy_relaunches_worker_on_demand_and_continues(tmp_path):
    package_id = "sub_host_routes"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("extension.register", "route.register"),
        source=_HOST_ROUTE_SOURCE,
    )
    manager = PluginRuntimeManager(permission_policy=PermissionPolicy(dev_mode=True))
    _MANAGERS.append(manager)
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED
    record = manager._records[package_id]  # noqa: SLF001 测试核验 worker 重拉
    old_info = manager.describe(package_id)["worker"]
    assert old_info["alive"] is True
    stop_record_worker(record, drop=True)
    assert record.worker is None

    response = _middleware()(
        _auth(
            rf.get(
                "/api/xadmin-ext/sub_host_routes/hello/bob?q=2",
                HTTP_X_REQUEST_ID="req-relaunch",
            )
        )
    )
    assert response.status_code == 201
    payload = json.loads(response.content)
    assert payload["method"] == "GET"
    assert payload["name"] == "bob"
    assert payload["query"] == {"q": ["2"]}
    assert payload["request_id"] == "req-relaunch"
    assert payload["user"] == {
        "id": 7,
        "username": "alice",
        "is_superuser": False,
        "is_staff": True,
        "is_authenticated": True,
    }
    assert payload["granted_permission"] is None
    info = manager.describe(package_id)["worker"]
    assert info["alive"] is True
    assert info["pid"] != old_info["pid"]
    assert manager.get(package_id).restart_count >= 1
    manager.unload(package_id)
    _assert_no_worker_process()


def test_route_proxy_works_in_async_middleware_chain():
    record, context = _record(
        permissions=(ROUTE_REGISTER,), worker=_FakeWorker(lambda f, a, k: {"body": {"async": True}})
    )
    handler = build_host_call_handler(record, context)
    assert (
        _host_call(
            handler,
            "register_route",
            pattern=r"^/api/xadmin-ext/acme_host_routes/async$",
            handler="view",
        )["ok"]
        is True
    )

    async def async_get_response(request: Any) -> HttpResponse:
        return HttpResponse("async-fallback")

    middleware = RuntimePluginRouteMiddleware(async_get_response)
    response = asyncio.run(middleware(_auth(rf.get("/api/xadmin-ext/acme_host_routes/async"))))
    assert response.status_code == 200
    assert json.loads(response.content) == {"async": True}
    context.cleanup()


_HOST_ROUTE_SOURCE = """
import xadmin_host

MENU_RESULT = []


def on_enable(ctx):
    MENU_RESULT.append(
        xadmin_host.register_menu(
            [{"name": "acme-page", "path": "/acme/page", "meta": {"title": "Acme Page"}}],
            contribution_id="acme.host.menu",
            priority=2,
        )
    )
    xadmin_host.register_route(
        r"^/api/xadmin-ext/sub_host_routes/hello/(?P<name>[^/]+)$",
        "hello_view",
        methods=["get"],
        name="acme-hello",
        metadata={"source": "worker"},
    )
    xadmin_host.register_route(r"^/api/xadmin-ext/sub_host_routes/broken$", "broken_view", methods=["get"])


def hello_view(request):
    return {
        "status": 201,
        "body": {
            "method": request["method"],
            "name": request["path_params"]["name"],
            "query": request["query"],
            "request_id": request["headers"].get("X-Request-Id"),
            "user": request.get("user"),
            "granted_permission": request.get("granted_permission"),
        },
        "headers": {"X-From-Plugin": "yes"},
    }


def broken_view(request):
    raise RuntimeError("plugin route boom")


def menu_result():
    return MENU_RESULT
"""


def _write_plugin(root: Path, package_id: str, *, permissions: tuple[str, ...], source: str) -> Path:
    write_manifest(root, package_id, permissions=permissions, sandbox={"mode": "subprocess"})
    write_plugin_source(root, source, rel="plugin.py")
    return root


def _assert_no_worker_process() -> None:
    psutil = pytest.importorskip("psutil")
    import os

    leftovers = [
        child
        for child in psutil.Process(os.getpid()).children(recursive=True)
        if "lifecycle_worker_server" in " ".join(child.cmdline())
    ]
    assert leftovers == []


def test_real_subprocess_worker_registers_menu_and_route(tmp_path):
    package_id = "sub_host_routes"
    root = _write_plugin(
        tmp_path / "pkg",
        package_id,
        permissions=("extension.register", "route.register"),
        source=_HOST_ROUTE_SOURCE,
    )
    manager = PluginRuntimeManager(permission_policy=PermissionPolicy(dev_mode=True))
    _MANAGERS.append(manager)
    manager.register(root)
    assert manager.enable(package_id).state is PluginState.ENABLED

    user = SimpleNamespace(username="alice")
    report = get_extension_hub().call(MENU_PROVIDER_POINT, user)
    assert list(report.results) == [
        [{"name": "acme-page", "path": "/acme/page", "meta": {"title": "Acme Page"}}],
    ]
    match = get_runtime_route_registry().match("/api/xadmin-ext/sub_host_routes/hello/bob", "GET")
    assert match is not None
    assert match.route.name == "acme-hello"
    assert match.route.metadata == {"source": "worker", "requires_auth": True}
    assert match.kwargs == {"name": "bob"}

    middleware = _middleware()
    response = middleware(
        _auth(
            rf.get(
                "/api/xadmin-ext/sub_host_routes/hello/bob?q=1",
                HTTP_X_REQUEST_ID="host-req-1",
                HTTP_AUTHORIZATION="Bearer should-not-forward",
                HTTP_COOKIE="sessionid=secret",
            )
        )
    )
    assert response.status_code == 201
    assert response["X-From-Plugin"] == "yes"
    assert response["Content-Type"].startswith("application/json")
    assert json.loads(response.content) == {
        "method": "GET",
        "name": "bob",
        "query": {"q": ["1"]},
        "request_id": "host-req-1",
        "user": {
            "id": 7,
            "username": "alice",
            "is_superuser": False,
            "is_staff": True,
            "is_authenticated": True,
        },
        "granted_permission": None,
    }
    assert "should-not-forward" not in response.content.decode("utf-8")

    broken = middleware(_auth(rf.get("/api/xadmin-ext/sub_host_routes/broken")))
    assert broken.status_code == 502
    assert json.loads(broken.content)["code"] == 1001

    record = manager._records[package_id]  # noqa: SLF001 测试核验动态注册返回值
    assert record.worker is not None
    assert record.worker.invoke("menu_result") == [{"contribution_id": "acme.host.menu"}]

    assert manager.unload(package_id).state is PluginState.DISCOVERED
    assert get_runtime_route_registry().has_routes() is False
    assert get_extension_hub().call(MENU_PROVIDER_POINT, user).results == ()
