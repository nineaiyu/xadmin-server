# -*- coding: utf-8 -*-
"""runtime 插件路由的认证 / CSRF 辅助（复用宿主 DRF 认证栈）。

``RuntimePluginRouteMiddleware`` 在 URL 解析与 DRF 视图之前分流 runtime 路由，
Django 的 session 认证（``AuthenticationMiddleware``）对 JWT Cookie 登录请求只会
得到 AnonymousUser。本模块沿用 ``DEFAULT_AUTHENTICATION_CLASSES``（含
``CookieJWTAuthentication`` / PAT 等）执行真实认证，不读取 Django session、也不把
调用方预置的 ``request.user`` 当作认证结果；Cookie 通道的非安全方法沿用
``CookieJWTAuthentication`` 的 Origin/Referer 校验，并对 runtime 路由收紧为
「Origin 与 Referer 都缺失也拒绝」（中间件绕过了 Django 的 URL 解析，CSRF
``process_view`` 不会执行）。

边界：普通 runtime 处理器不经过 DRF 视图派发，因此不执行视图级
``permission_classes`` 与 DRF 节流（throttling）；若处理器本身是 DRF ``APIView``，
仍由其自身 ``dispatch`` 执行视图级权限与节流。宿主认证、Cookie 通道 CSRF/Origin
强校验、路由 ``metadata.permission`` 权限点与 ``core.auth.policy`` 授权策略在此
显式复用。
"""

from django.http import HttpRequest, JsonResponse
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.request import Request as DRFRequest
from rest_framework.settings import api_settings
from rest_framework_simplejwt.settings import api_settings as jwt_settings

from common.core.auth.authentication import CookieJWTAuthentication, enforce_cookie_csrf, read_auth_cookie
from common.utils import get_logger

logger = get_logger(__name__)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_UNAUTHORIZED_DETAIL = "未登录或登录已过期"
_FORBIDDEN_DETAIL = "无权访问该插件路由"


def _detail_text(exc: APIException) -> str:
    detail = getattr(exc, "detail", None)
    if detail is None:
        return ""
    if isinstance(detail, str):
        return str(detail)
    if isinstance(detail, (list, tuple)):
        return "；".join(str(item) for item in detail)
    return str(detail)


def authenticate_header_value(request: HttpRequest | None = None) -> str:
    """按 DRF 口径取首个非空认证类的 ``WWW-Authenticate`` 值（无则回退 Bearer）。"""
    for authenticator_cls in api_settings.DEFAULT_AUTHENTICATION_CLASSES:
        try:
            header = authenticator_cls().authenticate_header(request)
        except Exception:  # noqa: BLE001 单个认证类取 challenge 失败不阻断 401 响应
            continue
        if header:
            return str(header)
    return "Bearer"


def unauthorized_response(request: HttpRequest | None = None) -> JsonResponse:
    """401 响应：沿用既有 JSON 契约并补 ``WWW-Authenticate`` 头。"""
    response = JsonResponse({"code": 1001, "detail": _UNAUTHORIZED_DETAIL, "data": None}, status=401)
    response["WWW-Authenticate"] = authenticate_header_value(request)
    return response


def forbidden_response(detail: str | None = None) -> JsonResponse:
    """403 响应：权限不足沿用既有文案；CSRF 等认证拒绝保留具体原因。"""
    return JsonResponse({"code": 1001, "detail": detail or _FORBIDDEN_DETAIL, "data": None}, status=403)


def _auth_failure_response(request: HttpRequest, exc: APIException) -> JsonResponse:
    status_code = int(getattr(exc, "status_code", 403) or 403)
    if status_code == 401:
        return unauthorized_response(request)
    detail = _detail_text(exc) or _FORBIDDEN_DETAIL
    if status_code == 403:
        response = forbidden_response(detail)
    else:
        response = JsonResponse({"code": 1001, "detail": detail, "data": None}, status=status_code)
    for name, value in (getattr(exc, "headers", None) or {}).items():
        response[name] = value
    return response


def _cookie_credentials_present(request: HttpRequest) -> bool:
    """凭证是否走 X-Token Cookie 通道（Authorization 头缺席时才可能）。"""
    if request.META.get(jwt_settings.AUTH_HEADER_NAME):
        return False
    return bool(read_auth_cookie(request, CookieJWTAuthentication.AUTH_ACCESS_COOKIE_NAME))


def enforce_runtime_cookie_csrf(request: HttpRequest) -> None:
    """runtime 路由 Cookie 通道非安全方法的 CSRF 校验（先于认证与 public 旁路）。

    - Bearer / PAT 头凭证不属浏览器自动携带的 Cookie 通道，不校验；
    - 安全方法不校验；
    - Cookie 通道的 Origin / Referer 均缺失时显式拒绝（比 CookieJWTAuthentication
      默认的 ``CSRF_REQUIRE_ORIGIN`` 更严：runtime 路由不走 Django CSRF process_view）；
    - 携带 Origin / Referer 时复用 ``enforce_cookie_csrf`` 的同源 / 可信源白名单判定。
    """
    if str(request.method or "").upper() in _SAFE_METHODS:
        return
    if not _cookie_credentials_present(request):
        return
    origin = str(request.META.get("HTTP_ORIGIN") or "").strip()
    referer = str(request.META.get("HTTP_REFERER") or "").strip()
    if not origin and not referer:
        raise PermissionDenied(_("Cross-site request rejected: Origin header is required"))
    enforce_cookie_csrf(request)


def authenticate_runtime_request(request: HttpRequest) -> JsonResponse | None:
    """用宿主 DRF 认证栈认证 runtime 路由请求。

    成功时把 DRF 认证出的真实 ``user`` / ``auth``（以及 PAT 的 ``pat_scopes``）写回
    原始 request 并返回 ``None``；失败返回 401/403（认证类 429 等按状态码透传）响应。
    不读取 Django session 预置的 ``request.user``，认证异常按未认证 fail-closed。
    """
    authenticators = [authenticator_cls() for authenticator_cls in api_settings.DEFAULT_AUTHENTICATION_CLASSES]
    try:
        drf_request = DRFRequest(request, authenticators=authenticators)
        user = drf_request.user
    except APIException as exc:
        return _auth_failure_response(request, exc)
    except Exception:  # noqa: BLE001 认证栈不可用 / 凭证校验异常：按未认证拒绝，不 fail-open
        logger.warning("runtime 路由认证异常，按未认证处理", exc_info=True)
        return unauthorized_response(request)
    if user is None or not getattr(user, "is_authenticated", False):
        return unauthorized_response(request)
    request.user = user
    request.auth = getattr(drf_request, "auth", None)
    pat_scopes = getattr(drf_request, "pat_scopes", None)
    if pat_scopes is not None:
        request.pat_scopes = pat_scopes
    return None


__all__ = [
    "authenticate_header_value",
    "authenticate_runtime_request",
    "enforce_runtime_cookie_csrf",
    "forbidden_response",
    "unauthorized_response",
]
