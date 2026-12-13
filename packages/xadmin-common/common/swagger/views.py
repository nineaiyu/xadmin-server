#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : views
# author : ly_13
# date : 8/12/2024

from typing import Any

from django.contrib.auth import login, logout
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.clickjacking import xframe_options_exempt
from drf_spectacular.utils import extend_schema
from drf_spectacular.views import (
    SpectacularJSONAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
    SpectacularYAMLAPIView,
)
from rest_framework.generics import GenericAPIView
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework_simplejwt.serializers import TokenObtainSerializer

from common.contracts import (
    LoginBlockUtil,
    LoginIpBlockUtil,
    evaluate_login_policy_for_request,
    get_login_mfa_methods,
    is_login_mfa_required,
)
from common.core.response import ApiResponse
from common.decorators import cache_response
from common.settings_contract import kernel_setting
from common.swagger.auth import API_DOCS_SESSION_FLAG
from common.utils.request import get_request_ip

# 文档站登录默认回跳（next 缺失或校验不通过时使用）
DOCS_DEFAULT_NEXT = "/api-docs/swagger/"


def _safe_next_url(request: Any) -> str:
    """登录回跳的同源校验：仅放行本站 host（request.get_host + ALLOWED_HOSTS）。

    ALLOWED_HOSTS 里的通配 "*" 不并入——那等于放行任意外部域，失去防护意义。
    """
    target = str(request.query_params.get("next") or "").strip() or DOCS_DEFAULT_NEXT
    allowed_hosts = {request.get_host()}
    allowed_hosts.update(host for host in kernel_setting("ALLOWED_HOSTS") if host and host != "*")
    if url_has_allowed_host_and_scheme(target, allowed_hosts=allowed_hosts, require_https=request.is_secure()):
        return target
    return DOCS_DEFAULT_NEXT


class ApiLogin(GenericAPIView):
    """接口文档的登录接口。

    与主登录链路同口径接入账号锁定与 IP 锁定（共用同一失败计数：失败累计、
    成功清零），另加独立更严限流（api_docs_login），避免文档站成为绕过
    主登录锁定/验证码的爆破旁路。
    """

    permission_classes = ()
    serializer_class = TokenObtainSerializer
    throttle_classes = [AnonRateThrottle, ScopedRateThrottle]
    throttle_scope = "api_docs_login"

    @extend_schema(exclude=True)
    @xframe_options_exempt  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def post(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        if not kernel_setting("SECURITY_LOGIN_ACCESS_ENABLED"):
            return ApiResponse(code=1001, detail=_("Login forbidden"))
        username = str(request.data.get("username") or "").strip()
        ipaddr = get_request_ip(request)
        login_block = LoginBlockUtil(username, ipaddr)
        ip_block = LoginIpBlockUtil(ipaddr)

        if ip_block.is_block() or login_block.is_block():
            return ApiResponse(
                code=1001,
                detail=_(
                    "The account has been locked (please contact admin to unlock it or try again after {} minutes)"
                ).format(kernel_setting("SECURITY_LOGIN_LIMIT_TIME")),
            )

        try:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
        except Exception:  # noqa: BLE001 登录校验异常统一按失败处理（防枚举）
            # 凭证错误与登录链路异常统一按失败处理（计数 + 限流），不回显差异避免账号枚举
            login_block.incr_failed_count()
            ip_block.set_block_if_need()
            return ApiResponse(code=1001, detail=_("Incorrect username/password"))

        user = serializer.user
        # 与主登录链路同口径：访问策略拒绝不建 session；要求 MFA 的账号引导到主登录页
        # （文档站登录没有二次验证交互面，不能在这里静默放行）。
        force_mfa, reject_detail = evaluate_login_policy_for_request(request, user, ipaddr)
        if reject_detail:
            return ApiResponse(code=1001, detail=reject_detail)
        methods = get_login_mfa_methods(user, request)
        mfa_required = is_login_mfa_required(user)
        if not mfa_required and force_mfa and methods:
            mfa_required = True
        if mfa_required and methods:
            return ApiResponse(
                code=1001,
                detail=_("This account requires MFA; please sign in from the main login page"),
            )

        login(request, user)
        request.session[API_DOCS_SESSION_FLAG] = True
        login_block.clean_failed_count()
        ip_block.clean_block_if_need()
        return redirect(_safe_next_url(request))

    @extend_schema(exclude=True)
    @xframe_options_exempt  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def get(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        if request.user.is_authenticated:
            return redirect(to="/api-docs/swagger/")
        return ApiResponse(detail=_("Please enter your account information to log in"))


class ApiLogout(GenericAPIView):
    permission_classes: list[type] = []

    @extend_schema(exclude=True)
    @xframe_options_exempt  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def get(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        logout(request)
        return redirect("/api-docs/login/")


class SchemaMixin:
    @xframe_options_exempt  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    @cache_response(timeout=60 * 5, key_func="get_cache_key")
    def get(self, *args: Any, **kwargs: Any) -> Any:
        return super().get(*args, **kwargs)  # type: ignore[misc]  # 宿主视图提供基类实现（mixin 模式）

    def get_cache_key(self, view_instance: Any, view_method: Any, request: Any, args: Any, kwargs: Any) -> str:
        func_name = f"{view_instance.__class__.__name__}_{view_method.__name__}"
        # 键含语言维度：schema 文案随请求语言变化，同用户跨语言不得共享缓存
        from django.utils.translation import get_language

        return f"{func_name}_{request.user.pk}_{get_language()}"


@extend_schema(exclude=True)
class JsonApi(SchemaMixin, SpectacularJSONAPIView):
    pass


@extend_schema(exclude=True)
class YamlApi(SchemaMixin, SpectacularYAMLAPIView):
    pass


@extend_schema(exclude=True)
class SwaggerUI(SchemaMixin, SpectacularSwaggerView):
    pass


@extend_schema(exclude=True)
class Redoc(SchemaMixin, SpectacularRedocView):
    pass
