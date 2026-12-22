#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : middleware
# author : ly_13
# date : 10/18/2024
import asyncio
import inspect
import json
import os
import re
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any, cast

from asgiref.sync import markcoroutinefunction, sync_to_async
from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, JsonResponse
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import PermissionDenied

from common.core.plugin.routes import RouteMatch, get_runtime_route_registry
from common.local import set_current_request
from common.utils import get_logger

from . import runtime_route_auth as route_auth

logger = get_logger(__name__)

#: 环境变量真值 / 假值口径（XADMIN_DEV_MODE / XADMIN_RUNTIME_ROUTE_AUTH）
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
#: 非调试环境忽略关闭鉴权开关时的告警去重标记（每个进程只告警一次）
_route_auth_warning_emitted = False


class SQLCountMiddleware:
    """SQL 计数响应头（DEBUG only）：依赖同步调试连接（connection.queries），
    按立项文档 §6.1 的第二种口径**有意保持同步**并显式声明边界。"""

    sync_capable = True

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        if not settings.DEBUG:
            raise MiddlewareNotUsed

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from django.db import connection

        response = self.get_response(request)
        response["X-SQL-COUNT"] = len(connection.queries) - 2
        return response


class StartMiddleware:
    """请求计时起点 + health 三段耗时改写（DEBUG_DEV only，生产 MiddlewareNotUsed）：
    有意保持同步并显式声明边界。"""

    sync_capable = True

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        if not settings.DEBUG_DEV:
            raise MiddlewareNotUsed

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request._s_time_start = time.time()
        response = self.get_response(request)
        request._s_time_end = time.time()
        if request.path == "/api/common/api/health":
            data = response.data
            data["pre_middleware_time"] = request._e_time_start - request._s_time_start
            data["api_time"] = request._e_time_end - request._e_time_start
            data["post_middleware_time"] = request._s_time_end - request._e_time_end
            response.content = json.dumps(data)
            response.headers["Content-Length"] = str(len(response.content))
            response.headers["Content-Type"] = "application/json"
        return response


class EndMiddleware:
    """请求计时终点（与 StartMiddleware 成对消费 `_e_time_*`，DEBUG_DEV only）：
    有意保持同步并显式声明边界。"""

    sync_capable = True

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        if not settings.DEBUG_DEV:
            raise MiddlewareNotUsed

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request._e_time_start = time.time()
        response = self.get_response(request)
        request._e_time_end = time.time()
        return response


def _module_gate_detail(request: HttpRequest) -> str:
    """模块网关 404 的文案（按请求语言翻译）。

    网关排在 `LocaleMiddleware` 之前（早退路径不经过语言协商），直接取 `_()` 会落到
    进程默认语言——英文界面会收到中文提示；这里按请求显式激活语言后再取文案，
    协商口径与 `LocaleMiddleware` 相同（Accept-Language / cookie / 默认语言）。
    """

    with translation.override(translation.get_language_from_request(request)):
        return str(_("Feature not enabled"))


class ModuleGateMiddleware:
    """功能模块裁剪的路由级拦截（见 packages/xadmin-common/common/core/modules.py）。

    命中「已停用模块」路由前缀的请求直接返回 404，语义等价于该功能不存在，
    避免出现「页面已隐藏、接口仍可达」的半残状态。未配置停用模块时零开销。
    响应体携带 ``module``（命中模块 id），供前端给出「模块已停用」专用提示。
    """

    sync_capable = True
    async_capable = True  # 请求相纯内存正则，双模留在事件循环

    def __init__(self, get_response: Callable[..., Any]) -> None:
        self.get_response = get_response
        self.async_mode = asyncio.iscoroutinefunction(self.get_response)
        if self.async_mode:
            markcoroutinefunction(self)

        from common.core.modules import disabled_route_patterns

        self.patterns = disabled_route_patterns()

    def __call__(self, request: HttpRequest) -> Any:
        if self.async_mode:
            return self.__acall__(request)
        module_id = self._match(request)
        if module_id:
            return self._forbidden(module_id, request)
        return self.get_response(request)

    async def __acall__(self, request: HttpRequest) -> Any:
        module_id = self._match(request)
        if module_id:
            return self._forbidden(module_id, request)
        return await self.get_response(request)

    def _match(self, request: HttpRequest) -> str | None:
        if not self.patterns:
            return None
        from common.core.modules import match_disabled_module

        return match_disabled_module(request.path)

    @staticmethod
    def _forbidden(module_id: str, request: HttpRequest) -> JsonResponse:
        return JsonResponse(
            {"code": 1001, "detail": _module_gate_detail(request), "data": None, "module": module_id},
            status=404,
        )


class RuntimePluginRouteMiddleware:
    """runtime 插件声明式路由分发（进程内路由表命中即调用处理器，无路由时零开销旁路）。

    挂在认证 / 会话 / 消息 / CSP / API 日志等中间件之后、``EndMiddleware`` 之前，并在
    ``RuntimePluginHttpInterceptorMiddleware`` 之内：处理器可读取 ``request.user``；命中时
    返回的响应（DRF ``Response`` 在此渲染）会继续经过外层中间件的响应阶段（CSP 安全头、
    X-Frame-Options、操作日志等）；未命中或方法不匹配时走原中间件链路（不经 URL 解析与
    view 中间件，如 CSRF ``process_view`` 不执行）。认证：Django session 不解 JWT Cookie，
    经 ``authenticate_runtime_request`` 复用宿主 DRF 认证栈，Cookie 非安全方法校验
    CSRF/Origin；认证后按普通 DRF 同口径校验 ``check_pat_scope``、``core.auth.policy`` 与
    路由权限码，401 附 ``WWW-Authenticate``。双模：sync 走 ``__call__``，ASGI 走 ``__acall__``。
    """

    sync_capable = True
    async_capable = True

    def __init__(self, get_response: Callable[..., Any]) -> None:
        self.get_response = get_response
        self.async_mode = asyncio.iscoroutinefunction(self.get_response)
        if self.async_mode:
            markcoroutinefunction(self)

    @staticmethod
    def _resolve_view(handler: Any) -> Callable[..., Any]:
        """把路由处理器归一为可调用视图（视图类走 ``as_view()``）。"""
        if inspect.isclass(handler):
            as_view = getattr(handler, "as_view", None)
            if not callable(as_view):
                raise TypeError(f"runtime 路由处理器类缺少 as_view()：{handler!r}")
            return cast(Callable[..., Any], as_view())
        if not callable(handler):
            raise TypeError(f"runtime 路由处理器不可调用：{handler!r}")
        return cast(Callable[..., Any], handler)

    @staticmethod
    def _finalize(response: Any) -> HttpResponse:
        """校验响应类型并渲染未渲染的模板响应（DRF ``Response`` 在此落盘为 JSON）。"""
        if not isinstance(response, HttpResponse):
            raise TypeError(f"runtime 路由处理器必须返回 HttpResponse，实际为 {type(response).__name__}")
        render = getattr(response, "render", None)
        if callable(render) and getattr(response, "is_rendered", True) is False:
            rendered = render()
            if isinstance(rendered, HttpResponse):
                response = rendered
        return response

    def __call__(self, request: HttpRequest) -> Any:
        if self.async_mode:
            return self.__acall__(request)
        registry = get_runtime_route_registry()
        if not registry.has_routes():
            return self.get_response(request)
        match = registry.match(request.path, request.method)
        if match is None:
            return self.get_response(request)
        return self._invoke(match, request)

    async def __acall__(self, request: HttpRequest) -> Any:
        registry = get_runtime_route_registry()
        if not registry.has_routes():
            return await self.get_response(request)
        match = registry.match(request.path, request.method)
        if match is None:
            return await self.get_response(request)
        return await self._invoke_async(match, request)

    @staticmethod
    def _dev_mode_enabled() -> bool:
        raw = os.environ.get("XADMIN_DEV_MODE", "").strip().lower()
        return raw in _TRUE_VALUES

    @staticmethod
    def _route_auth_enabled() -> bool:
        """默认强制登录；仅 DEBUG 或 XADMIN_DEV_MODE 真值下允许关闭开关生效。"""
        raw = os.environ.get("XADMIN_RUNTIME_ROUTE_AUTH", "").strip().lower()
        if raw not in _FALSE_VALUES:
            return True
        if bool(getattr(settings, "DEBUG", False)) or RuntimePluginRouteMiddleware._dev_mode_enabled():
            return False
        global _route_auth_warning_emitted
        if not _route_auth_warning_emitted:
            _route_auth_warning_emitted = True
            logger.warning(
                "XADMIN_RUNTIME_ROUTE_AUTH=%s 仅在 DEBUG 或 XADMIN_DEV_MODE 下允许关闭鉴权，当前环境已忽略该开关",
                raw,
            )
        return True

    @staticmethod
    def _route_metadata(match: RouteMatch) -> dict[str, Any]:
        metadata = match.route.metadata
        return dict(metadata) if isinstance(metadata, Mapping) else {}

    @staticmethod
    def _is_public(metadata: Mapping[str, Any]) -> bool:
        return metadata.get("public") is True and metadata.get("requires_auth") is False

    @staticmethod
    def _permission_code(metadata: Mapping[str, Any]) -> str:
        permission = metadata.get("permission")
        return permission.strip() if isinstance(permission, str) else ""

    @staticmethod
    def _permission_allowed(permission: str, codes: set[str]) -> bool:
        """所需权限码是否被用户权限码集合覆盖（支持 ``*`` 与 ``prefix.*`` / ``prefix:*``）。"""
        if permission in codes or "*" in codes:
            return True
        for granted in codes:
            for suffix in (".*", ":*"):
                if not granted.endswith(suffix):
                    continue
                base = granted[:-2]
                if permission == base or permission.startswith((f"{base}.", f"{base}:")):
                    return True
        return False

    @classmethod
    def _has_permission(cls, request: HttpRequest, permission: str) -> bool:
        user = getattr(request, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "is_superuser", False):
            return True
        try:
            from common.core.permission import get_user_permission_codes

            codes = get_user_permission_codes(user, getattr(request, "method", None))
        except Exception as exc:  # noqa: BLE001 权限表 / 缓存异常时 fail-closed，避免越权放行
            logger.warning("runtime 路由权限校验异常（按无权限处理）：%s", exc)
            return False
        return cls._permission_allowed(permission, set(codes or ()))

    def _authorization_error(self, match: RouteMatch, request: HttpRequest) -> HttpResponse | None:
        metadata = self._route_metadata(match)
        try:
            route_auth.enforce_runtime_cookie_csrf(request)
        except PermissionDenied as exc:
            return route_auth.forbidden_response(str(exc.detail))
        if self._is_public(metadata):
            return None
        if not self._route_auth_enabled():
            return None
        denied = route_auth.authenticate_runtime_request(request)
        if denied is not None:
            return denied
        from common.core.permission import check_pat_scope, enforce_auth_policy

        if not check_pat_scope(request):
            return route_auth.forbidden_response(str(_("PAT scope does not allow this path")))
        try:
            enforce_auth_policy(request, match.route.handler)
        except PermissionDenied:
            return route_auth.forbidden_response()
        if (permission := self._permission_code(metadata)) and not self._has_permission(request, permission):
            return route_auth.forbidden_response()
        if permission:
            request._xadmin_granted_permission = permission
        return None

    def _invoke(self, match: RouteMatch, request: HttpRequest) -> HttpResponse:
        denied = self._authorization_error(match, request)
        if denied is not None:
            return denied
        view = self._resolve_view(match.route.handler)
        return self._finalize(view(request, **match.kwargs))

    async def _invoke_async(self, match: RouteMatch, request: HttpRequest) -> HttpResponse:
        denied = await sync_to_async(self._authorization_error, thread_sensitive=True)(match, request)
        if denied is not None:
            return denied
        view = self._resolve_view(match.route.handler)
        if inspect.iscoroutinefunction(view):
            response = await view(request, **match.kwargs)
        else:
            response = await sync_to_async(view, thread_sensitive=True)(request, **match.kwargs)
            if inspect.isawaitable(response):
                response = await response
        return self._finalize(response)


class RuntimePluginHttpInterceptorMiddleware:
    """runtime 插件 HTTP 请求 / 响应拦截器（无贡献时零开销旁路）。

    挂在 ``AuthenticationMiddleware`` 之后、``RuntimePluginRouteMiddleware`` 之前：
    request 阶段可读取 ``request.user``，拦截范围覆盖普通视图与 runtime 路由。
    ``phase="request"`` 时任一贡献返回 ``HttpResponse`` 即短路；``phase="response"``
    时可原地修改 response（如头改写），返回 ``HttpResponse`` 则替换。贡献异常由
    扩展点调用隔离，不影响主链路。双模中间件：sync 链走 ``__call__``，ASGI 链走 ``__acall__``。
    """

    sync_capable = True
    async_capable = True

    def __init__(self, get_response: Callable[..., Any]) -> None:
        self.get_response = get_response
        self.async_mode = asyncio.iscoroutinefunction(self.get_response)
        if self.async_mode:
            markcoroutinefunction(self)

    @staticmethod
    def _has_contributions() -> bool:
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import HTTP_INTERCEPTOR_POINT

        return bool(get_extension_hub().registry.list_contributions(HTTP_INTERCEPTOR_POINT))

    @staticmethod
    def _call(request: HttpRequest, phase: str, response: Any = None) -> list[Any]:
        from common.core.plugin.hub import get_extension_hub
        from common.core.plugin.standard_points import HTTP_INTERCEPTOR_POINT

        try:
            report = get_extension_hub().call(
                HTTP_INTERCEPTOR_POINT,
                request,
                context={"phase": phase, "response": response},
            )
        except Exception:  # noqa: BLE001 扩展点不可用（如注册表被清空）时旁路主链路
            return []
        return list(report.results)

    @staticmethod
    def _pick_response(results: list[Any]) -> HttpResponse | None:
        """取首个 HttpResponse 结果；其他返回值忽略（短路 / 替换语义）。"""
        for result in results:
            if isinstance(result, HttpResponse):
                return result
        return None

    def _intercept_request(self, request: HttpRequest) -> HttpResponse | None:
        return self._pick_response(self._call(request, "request"))

    def _intercept_response(self, request: HttpRequest, response: HttpResponse) -> HttpResponse:
        replaced = self._pick_response(self._call(request, "response", response))
        return replaced if replaced is not None else response

    def __call__(self, request: HttpRequest) -> Any:
        if self.async_mode:
            return self.__acall__(request)
        if not self._has_contributions():
            return self.get_response(request)
        short_circuit = self._intercept_request(request)
        if short_circuit is not None:
            return short_circuit
        response = self.get_response(request)
        return self._intercept_response(request, response)

    async def __acall__(self, request: HttpRequest) -> Any:
        if not self._has_contributions():
            return await self.get_response(request)
        short_circuit = await sync_to_async(self._intercept_request, thread_sensitive=True)(request)
        if short_circuit is not None:
            return short_circuit
        response = await self.get_response(request)
        return await sync_to_async(self._intercept_response, thread_sensitive=True)(request, response)


class RequestMiddleware:
    """请求 ID 透传与 current_request 上下文装配（链首）。

    双模中间件：sync 链（WSGI / 测试）走 `__call__`，ASGI 链走 `__acall__`
    留在事件循环执行；`set_current_request` 经 contextvars 存储（packages/xadmin-common/common/local.py）
    在同步视图线程经 sync_to_async 的 context 复制照常可读。
    """

    sync_capable = True
    async_capable = True

    def __init__(self, get_response: Callable[..., Any]) -> None:
        self.get_response = get_response
        self.async_mode = asyncio.iscoroutinefunction(self.get_response)
        if self.async_mode:
            markcoroutinefunction(self)

    @staticmethod
    def get_request_uuid(request: HttpRequest) -> Any:
        # 优先沿用网关/上游传入的请求 ID，便于跨服务日志串联；无则生成新的
        upstream_id = re.sub(r"[^0-9a-zA-Z\-_]", "", request.headers.get("X-Request-Id", ""))[:64]
        return upstream_id or uuid.uuid4()

    def __call__(self, request: HttpRequest) -> Any:
        if self.async_mode:
            return self.__acall__(request)
        return self._handle_sync(request)

    async def __acall__(self, request: HttpRequest) -> Any:
        request.request_uuid = self.get_request_uuid(request)
        set_current_request(request)
        response = await self.get_response(request)
        # 回写响应头，便于前端/网关按请求 ID 关联日志与反馈问题
        response["X-Request-Id"] = str(request.request_uuid)
        return response

    def _handle_sync(self, request: HttpRequest) -> Any:
        request.request_uuid = self.get_request_uuid(request)
        set_current_request(request)
        response = self.get_response(request)
        response["X-Request-Id"] = str(request.request_uuid)
        return response


class RefererCheckMiddleware:
    """Referer 同源校验（默认关：纯 header 判断，双模零成本对齐）。"""

    sync_capable = True
    async_capable = True

    def __init__(self, get_response: Callable[..., Any]) -> None:
        if not settings.REFERER_CHECK_ENABLED:
            raise MiddlewareNotUsed
        self.get_response = get_response
        self.async_mode = asyncio.iscoroutinefunction(self.get_response)
        if self.async_mode:
            markcoroutinefunction(self)
        self.http_pattern = re.compile("https?://")

    def check_referer(self, request: HttpRequest) -> bool:
        referer = request.META.get("HTTP_REFERER", "")
        referer = self.http_pattern.sub("", referer)
        if not referer:
            return True
        remote_host = request.get_host()
        # 站点边界锚定：`xadmin.example.com.evil.com` 不得命中 `xadmin.example.com`
        return referer == remote_host or referer.startswith(f"{remote_host}/")

    def __call__(self, request: HttpRequest) -> Any:
        if self.async_mode:
            return self.__acall__(request)
        if not self.check_referer(request):
            return HttpResponseForbidden("CSRF CHECK ERROR")
        return self.get_response(request)

    async def __acall__(self, request: HttpRequest) -> Any:
        if not self.check_referer(request):
            return HttpResponseForbidden("CSRF CHECK ERROR")
        return await self.get_response(request)
