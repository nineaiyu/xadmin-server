#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : userinfo
# author : ly_13
# date : 6/16/2023
import json
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser

from audit.contracts import OperationLog
from common.core.modelset import ChoicesAction, DetailUpdateModelSet, UploadFileAction
from common.core.permission import IsAuthenticated
from common.core.response import ApiResponse
from common.core.throttle import PasswordVerifyThrottle
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from common.utils.verify_code import TokenTempCache
from identity.models import UserInfo
from identity.notifications import ResetPasswordSuccessMsg
from identity.serializers.user import PASSWORD_DECRYPT_FAILED_MESSAGE, is_password_decrypt_failure
from identity.serializers.userinfo import (
    ChangePasswordSerializer,
    UserInfoSerializer,
    VerifyPasswordSerializer,
)
from identity.utils.auth import verify_sms_email_code
from mfa.cache import UserConfirmStateCache
from mfa.confirm import UserConfirmation
from mfa.const import ConfirmType
from settings.contracts import ResetBlockUtil

logger = get_logger(__name__)


class UserInfoViewSet(DetailUpdateModelSet, ChoicesAction, UploadFileAction):
    """个人"""

    serializer_class = UserInfoSerializer
    FILE_UPLOAD_FIELD = "avatar"
    choices_models = [UserInfo]
    queryset = UserInfo.objects.none()

    def get_object(self) -> Any:
        return self.request.user

    def get_queryset(self) -> Any:
        return UserInfo.objects.filter(pk=self.request.user.pk)

    def retrieve(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """获取个人信息"""
        data = super().retrieve(request, *args, **kwargs).data
        # 巡检处置联动：管理员要求改密时随用户信息下发（刷新页面后仍能引导改密；
        # 改密成功由 record_password_hash 自动清除标记）。注意写入 data 子字典——
        # 前端读 res.data.must_change_password（UserInfo 载荷内）
        payload = data.get("data") if isinstance(data, dict) else None
        if isinstance(payload, dict):
            payload["must_change_password"] = bool(getattr(request.user, "must_change_password", False))
            # 用户模拟态：随用户信息下发发起人摘要（前端据此渲染「模拟用户中」横幅；
            # 硬刷新后横幅不丢——状态跟 token 走，不落在前端本地存储）
            from identity.utils.impersonation import get_impersonator_pk

            imp_pk = get_impersonator_pk(request)
            if imp_pk:
                impersonator = UserInfo.objects.filter(pk=imp_pk).first()
                if impersonator:
                    payload["impersonator"] = {
                        "pk": impersonator.pk,
                        "username": impersonator.username,
                        "nickname": impersonator.nickname,
                    }
        # 水印配置随用户信息下发（应用/刷新时机在客户端 App.vue）
        return ApiResponse(
            **data,
            config={
                "FRONT_END_WEB_WATERMARK_ENABLED": settings.FRONT_END_WEB_WATERMARK_ENABLED,
                "FRONT_END_WEB_WATERMARK_TEXT": settings.FRONT_END_WEB_WATERMARK_TEXT,
                "FRONT_END_WEB_WATERMARK_PATHS": settings.FRONT_END_WEB_WATERMARK_PATHS,
                "FRONT_END_WEB_WATERMARK_FONT_SIZE": settings.FRONT_END_WEB_WATERMARK_FONT_SIZE,
                "FRONT_END_WEB_WATERMARK_OPACITY": settings.FRONT_END_WEB_WATERMARK_OPACITY,
                "FRONT_END_WEB_WATERMARK_ROTATE": settings.FRONT_END_WEB_WATERMARK_ROTATE,
                "FRONT_END_WEB_WATERMARK_COLOR": settings.FRONT_END_WEB_WATERMARK_COLOR,
            },
        )

    @extend_schema(
        responses=get_default_response_schema(
            {
                "data": build_object_type(
                    properties={
                        "challenge": build_basic_type(OpenApiTypes.STR),
                        "expires_in": build_basic_type(OpenApiTypes.NUMBER),
                    }
                )
            }
        )
    )
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["get"],
        detail=False,
        url_path="password-challenge",
        permission_classes=[IsAuthenticated],
    )
    def password_challenge(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """修改{cls}密码加密挑战

        下发改密口令加密挑战（v4 密钥材料：随机、5 分钟有效、重复调用轮换）：
        改密前端以挑战为密钥加密新旧口令，替代历史 username 可预测密钥协议
        （存量客户端密文继续兼容解密，见 decrypt_submitted_password）
        """
        from identity.serializers.userinfo import PASSWORD_CHALLENGE_TTL, issue_password_challenge

        return ApiResponse(
            data={"challenge": issue_password_challenge(request.user), "expires_in": PASSWORD_CHALLENGE_TTL}
        )

    @extend_schema(responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="reset-password",
        serializer_class=ChangePasswordSerializer,
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def reset_password(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """修改{cls}密码（敏感操作：需密码二次确认）"""
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            serializer.save()
        except ValidationError as exc:
            if not is_password_decrypt_failure(exc):
                raise
            # 密文模式下改密口令解密失败：以业务码 1001 应答（与建号/忘记密码拒绝同口径）
            return ApiResponse(code=1001, detail=PASSWORD_DECRYPT_FAILED_MESSAGE, status=400)
        # 密码变更后清除旧确认状态（密码本身是确认方式之一）
        UserConfirmStateCache(request.user).clear()
        ResetPasswordSuccessMsg(instance, request).publish_async()
        return ApiResponse()

    @extend_schema(
        request=VerifyPasswordSerializer,
        responses=get_default_response_schema(),
    )
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="verify-password",
        serializer_class=VerifyPasswordSerializer,
        throttle_classes=[PasswordVerifyThrottle],
    )
    def verify_password(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """核验当前登录用户口令

        锁屏解锁等；不签发凭证、不改动任何状态
        """
        serializer = self.get_serializer(request.user, data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except ValidationError as exc:
            if not is_password_decrypt_failure(exc):
                raise
            # 密文模式下解密失败：以业务码 1001 应答（与改密/建号拒绝同口径）
            return ApiResponse(code=1001, detail=PASSWORD_DECRYPT_FAILED_MESSAGE, status=400)
        if not request.user.check_password(serializer.validated_data["password"]):
            # 失败留痕：口令核验是敏感入口，连续失败可在操作日志里定位来源
            try:
                OperationLog.objects.create(
                    module="User:verify-password",
                    object_pk=str(request.user.pk),
                    path=request.path,
                    changes=json.dumps({"result": "failed"}, ensure_ascii=False),
                )
            except Exception as e:  # noqa: BLE001 审计失败不阻断口令核验主流程
                logger.warning(f"write verify-password audit failed:{e}")
            return ApiResponse(code=1002, detail=_("The password is incorrect"), status=400)
        return ApiResponse(detail=_("Verification successful"))

    @extend_schema(
        request=OpenApiRequest(build_object_type(properties={"file": build_basic_type(OpenApiTypes.BINARY)})),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False, parser_classes=(MultiPartParser,))  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def upload(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """上传{cls}头像"""
        return super().upload(request, *args, **kwargs)

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={
                    "verify_token": build_basic_type(OpenApiTypes.STR),
                    "verify_code": build_basic_type(OpenApiTypes.STR),
                },
                required=["verify_token", "verify_code"],
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="bind",
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def bind(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """绑定{cls}邮箱或手机

        敏感操作：需密码二次确认
        """
        query_key, target, verify_token = verify_sms_email_code(
            request, ResetBlockUtil, scenes=("bind_email", "bind_phone")
        )
        # 唯一性冲突只能拒绝，不能迁移归属：清除他人绑定会让受害者的邮箱/手机登录、
        # 找回密码与通知同时失效（对象级越权写）。如需换绑由管理员在用户管理页操作。
        if UserInfo.objects.filter(**{query_key: target}).exclude(pk=request.user.pk).exists():
            raise ValidationError({"detail": _("This email or phone number is already bound to another account")})
        setattr(request.user, query_key, target)
        request.user.save(update_fields=(query_key,))
        # 手机/邮箱变更影响短信、邮件验证方式可用性，清除旧确认状态
        UserConfirmStateCache(request.user).clear()
        TokenTempCache.expired_cache_token(verify_token)
        return ApiResponse()
