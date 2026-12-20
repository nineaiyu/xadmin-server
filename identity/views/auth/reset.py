#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : reset
# author : ly_13
# date : 8/10/2024
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.generics import GenericAPIView

from common.core.response import ApiResponse
from common.core.throttle import ResetPasswordThrottle
from common.swagger.utils import get_default_response_schema
from common.utils.verify_code import TokenTempCache
from identity.models import UserInfo
from identity.models.ldap import LdapUserBinding
from identity.utils.auth import decrypt_submitted, request_payload, verify_sms_email_code
from settings.contracts import (
    ResetBlockUtil,
    check_history_password,
    check_leak_password,
    check_password_rules,
    record_password_hash,
    sms_service_ready,
)


class ResetPasswordAPIView(GenericAPIView):
    """重置密码"""

    permission_classes: list[type] = []
    authentication_classes: list[type] = []
    throttle_classes = [ResetPasswordThrottle]

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={
                    "verify_token": build_basic_type(OpenApiTypes.STR),
                    "verify_code": build_basic_type(OpenApiTypes.STR),
                }
            )
        ),
        responses=get_default_response_schema(),
    )
    def post(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """重置密码"""
        # 重置开关强校验:关闭后接口层同样拒绝(关闭前已发出的验证码一并作废)
        if not settings.SECURITY_RESET_PASSWORD_ACCESS_ENABLED:
            return ApiResponse(code=1001, detail=_("Reset password forbidden"))
        query_key, target, verify_token = verify_sms_email_code(request, ResetBlockUtil, scenes=("reset",))
        # 通道开关复核:与验证码登录同口径,防止发码后关闭通道绕过；短信通道同理要求组件可用
        channel_enabled = {
            "email": settings.SECURITY_RESET_PASSWORD_BY_EMAIL_ENABLED and settings.EMAIL_ENABLED,
            "phone": settings.SECURITY_RESET_PASSWORD_BY_SMS_ENABLED and sms_service_ready(),
        }.get(query_key)
        if channel_enabled is False:
            return ApiResponse(code=1001, detail=_("Reset password forbidden"))
        password = request_payload(request).get("password")
        if not password:
            return ApiResponse(code=1004, detail=_("Operation failed. Abnormal data"))

        if settings.SECURITY_RESET_PASSWORD_ENCRYPTED_ENABLED:
            password = decrypt_submitted(password, verify_token)

        instance = UserInfo.objects.filter(is_active=True, **{query_key: target}).first()
        if instance is None:
            # 与发码阶段「不暴露账号是否存在」同口径：统一按验证码失效处理
            return ApiResponse(code=1002, detail=_("The verification code has expired, please request a new one"))
        if LdapUserBinding.objects.filter(user=instance).exists():
            # LDAP 绑定用户密码由目录管理，本地重置入口直接拒绝
            return ApiResponse(
                code=1002, detail=_("Password is managed by the LDAP directory and cannot be changed locally")
            )
        if not check_password_rules(password, instance.is_superuser):
            return ApiResponse(code=1002, detail=_("Password does not match security rules"))
        if check_leak_password(password):
            return ApiResponse(code=1002, detail=_("Password has been leaked, please change to another one"))
        if check_history_password(instance, password):
            return ApiResponse(
                code=1002,
                detail=_("Password cannot reuse the recent %(count)s passwords")
                % {"count": settings.SECURITY_PASSWORD_HISTORY_COUNT},
            )
        instance.set_password(password)
        instance.modifier = instance
        instance.save(update_fields=["password", "modifier"])
        record_password_hash(instance, instance.password)
        from identity.utils.session import revoke_user_credentials

        revoke_user_credentials(instance.pk, operator=instance)
        TokenTempCache.expired_cache_token(verify_token)
        return ApiResponse(detail=_("Reset password success, return to login page"))
