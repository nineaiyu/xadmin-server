#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : views
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.viewsets import GenericViewSet

from common.core.permission import IsAuthenticated
from common.core.response import ApiResponse
from common.core.throttle import VerifyCodeThrottle
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from common.utils.request import get_request_ip
from mfa import recovery
from mfa.backends import MFA_BACKEND_CLASSES, get_enabled_backends
from mfa.backends.otp import OtpBackend
from mfa.cache import OtpBindCache, UsedOtpCodeCache, UserConfirmStateCache
from mfa.confirm import UserConfirmation
from mfa.const import CONFIRM_TYPE_TTL_SETTING, ConfirmType
from mfa.serializers import ConfirmSerializer, OtpBindConfirmSerializer, SendCodeSerializer
from mfa.services import (
    get_confirm_methods,
    get_mfa_block_message,
    is_method_binding_allowed,
    send_user_mfa_code,
    verify_user_confirm,
)
from settings.contracts import MFABlockUtils

logger = get_logger(__name__)


def _get_confirm_type(value: Any) -> Any:
    return value if value in ConfirmType.values else ConfirmType.MFA


def _binding_disallowed(user: Any, backend_name: str) -> bool:
    """绑定入口与验证同口径：该方式不在账号方式白名单（交集）内则拒绝绑定。

    验证侧 ``get_enabled_backends`` 本就按白名单过滤，但绑定入口此前不校验——
    共享账号（如公开演示账号）被他人绑定 MFA 后，策略强制二次验证会锁死共享登录。
    判定实现在 mfa.services.is_method_binding_allowed（契约层）。
    """
    return not is_method_binding_allowed(user, backend_name)


def _missing_backup_channel(user: Any) -> bool:
    """绑定 OTP 要求至少一个备用挑战渠道（短信/邮件）。

    只约束用户层：部署侧没有任何**该账号可用**的挑战渠道时不拦截——纯 OTP 部署以
    恢复码为唯一自救通道，强制只会让 MFA 无法开启；账号策略（全局 / 角色 / 用户
    白名单交集）把短信邮件都排除时同理，否则会要求用户配置一个策略禁止使用、
    验证侧也不会出现的渠道，绑定入口变成永久死路。存在可用渠道而用户一个都没
    配置时拒绝，避免设备全丢后除管理员 reset 外无任何入口。Passkey 属持有型因素
    而非挑战渠道，不计入。
    """
    challenge_backends = [cls for cls in MFA_BACKEND_CLASSES if cls.challenge_required]
    usable_backends = [
        cls for cls in challenge_backends if cls.global_enabled() and is_method_binding_allowed(user, cls.name)
    ]
    if not usable_backends:
        return False
    user_channels = {b.name for b in get_enabled_backends(user) if b.challenge_required}
    return not user_channels


def _state_expire_at(state: Any) -> int | None:
    if not state:
        return None
    # 防御旧版本/损坏缓存结构：缺键按「已过期」处理（None），不抛 KeyError
    state_type = state.get("type") if isinstance(state, dict) else None
    if state_type not in CONFIRM_TYPE_TTL_SETTING or "time" not in state:
        return None
    ttl = int(getattr(settings, CONFIRM_TYPE_TTL_SETTING[state_type]))
    return int(state["time"] + ttl)


class UserConfirmViewSet(GenericViewSet):
    """敏感操作二次验证

    前端交互流程：请求敏感 API 收到 412（type=user_confirm_required）后，
    1. GET  /api/mfa/confirm?confirm_type=mfa      获取可用验证方式渲染验证弹窗；
    2. POST /api/mfa/confirm/send-code             挑战型方式（短信/邮件）先下发验证码；
    3. POST /api/mfa/confirm                       提交验证，通过后有效期内免重复验证。
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[{"name": "confirm_type", "in": "query", "schema": {"type": "string", "enum": ConfirmType.values}}],
        responses=get_default_response_schema(),
    )
    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """获取可用验证方式与当前确认状态"""
        confirm_type = _get_confirm_type(request.query_params.get("confirm_type"))
        state_cache = UserConfirmStateCache(request.user)
        state = state_cache.get()
        return ApiResponse(
            data={
                "confirm_type": confirm_type,
                "methods": get_confirm_methods(request.user, request, confirm_type),
                "confirmed": state_cache.is_valid_for(confirm_type),
                "expire_at": _state_expire_at(state),
            }
        )

    @extend_schema(request=ConfirmSerializer, responses=get_default_response_schema())
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """提交验证：校验通过后写入确认状态"""
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        confirm_type = serializer.validated_data["confirm_type"]
        ok, msg = verify_user_confirm(
            request.user,
            serializer.validated_data["method"],
            serializer.validated_data["code"],
            request=request,
            confirm_type=confirm_type,
        )
        if not ok:
            return ApiResponse(code=1002, detail=msg)
        return ApiResponse(
            data={"expire_at": _state_expire_at(UserConfirmStateCache(request.user).get())},
            detail=_("Verification successful"),
        )

    @extend_schema(request=SendCodeSerializer, responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="send-code",
        serializer_class=SendCodeSerializer,
        throttle_classes=[VerifyCodeThrottle],
    )
    def send_code(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """发送挑战验证码（短信/邮件）"""
        serializer = SendCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # 已锁定账号不再发码：否则锁定态仍可反复烧短信/邮件配额
        locked = get_mfa_block_message(request.user, get_request_ip(request))
        if locked:
            return ApiResponse(code=1002, detail=str(locked))
        ok, msg = send_user_mfa_code(request.user, serializer.validated_data["method"], request=request)
        if not ok:
            return ApiResponse(code=1002, detail=msg)
        return ApiResponse(detail=_("The verification code has been sent"))


class UserOTPViewSet(GenericViewSet):
    """个人 OTP(TOTP) 绑定管理"""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses=get_default_response_schema())
    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """获取绑定状态"""
        return ApiResponse(
            data={
                "enabled": request.user.mfa_enabled,
                "bound": bool(request.user.otp_secret_key),
                "phone": request.user.phone,
                "email": request.user.email,
            }
        )

    @extend_schema(responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="start",
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def start(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """发起绑定

        生成候选密钥与 otpauth URI（前端渲染二维码）

        绑定会改变登录因子：与关闭/解绑同口径，需本人密码二次确认（未确认返回 412）。
        """
        if _binding_disallowed(request.user, OtpBackend.name):
            return ApiResponse(code=1001, detail=_("MFA method is not allowed by account policy"))
        if request.user.mfa_enabled:
            return ApiResponse(code=1001, detail=_("OTP is already bound"))
        if _missing_backup_channel(request.user):
            return ApiResponse(
                code=1001, detail=_("Bind at least one backup challenge channel (email or SMS) before enabling OTP")
            )
        bind_cache = OtpBindCache(request.user)
        secret = bind_cache.get_secret()
        if not secret:
            secret = OtpBackend.generate_secret()
            bind_cache.set_secret(secret)
        return ApiResponse(data={"secret": secret, "uri": OtpBackend.get_provisioning_uri(request.user, secret)})

    @extend_schema(request=OtpBindConfirmSerializer, responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="confirm",
        serializer_class=OtpBindConfirmSerializer,
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def confirm(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """确认绑定

        校验动态码后写入密钥，并自动开启登录 MFA

        绑定的落库动作同样要求密码二次确认：仅持有会话不足以接管登录因子。
        绑定成功同时生成一批恢复码（``data.recovery_codes``，明文仅此一次展示）。
        候选密钥未入库（check_code 依赖入库密钥），此处直接 verify_code；
        但同样占用「同码一次」：确认成功后该动态码不可再用于登录/重新开启，
        验码失败自动释放占位，不影响重试（``test`` 端点保持豁免，见其说明）。
        """
        user = request.user
        if _binding_disallowed(user, OtpBackend.name):
            return ApiResponse(code=1001, detail=_("MFA method is not allowed by account policy"))
        if user.mfa_enabled:
            return ApiResponse(code=1001, detail=_("OTP is already bound"))
        if _missing_backup_channel(user):
            return ApiResponse(
                code=1001, detail=_("Bind at least one backup challenge channel (email or SMS) before enabling OTP")
            )
        secret = OtpBindCache(user).get_secret()
        if not secret:
            return ApiResponse(code=1001, detail=_("Please start binding first"))

        serializer = OtpBindConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        block = MFABlockUtils(user.username, get_request_ip(request))
        if block.is_block():
            return ApiResponse(code=1001, detail=_("Too many failures, the account has been locked"))
        code = serializer.validated_data["code"]
        used = UsedOtpCodeCache(user, code)
        if not used.acquire():
            return ApiResponse(code=1002, detail=_("The verification code has already been used"))
        if not OtpBackend.verify_code(secret, code):
            used.release()
            block.incr_failed_count()
            return ApiResponse(code=1002, detail=_("The OTP verification code is incorrect"))
        block.clean_failed_count()

        user.otp_secret_key = secret
        user.mfa_level = get_user_model().MFALevelChoices.ENABLED
        user.save(update_fields=["otp_secret_key", "mfa_level"])
        OtpBindCache(user).clear()
        codes = recovery.generate_codes(user)
        return ApiResponse(data={"recovery_codes": codes}, detail=_("OTP binding successful"))

    @extend_schema(responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="close",
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def close(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """关闭登录二次验证

        敏感操作：需先通过二次验证，未验证时返回 412

        仅停用开关，保留已绑定的密钥，重新开启时校验动态码即可，无需重新扫码。
        """
        user = request.user
        if not user.otp_secret_key:
            return ApiResponse(code=1001, detail=_("OTP is not bound"))
        user.mfa_level = get_user_model().MFALevelChoices.DISABLED
        user.save(update_fields=["mfa_level"])
        return ApiResponse(detail=_("Login MFA disabled"))

    @extend_schema(request=OtpBindConfirmSerializer, responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="open", serializer_class=OtpBindConfirmSerializer)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def open(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """重新开启登录二次验证

        密钥保留时校验一次动态码证明持有，无需重新扫码。
        走 ``check_code``（UsedOtpCodeCache 原子占位防同码重放，验码失败
        自动释放不占位、不影响重试）。
        """
        user = request.user
        if _binding_disallowed(user, OtpBackend.name):
            return ApiResponse(code=1001, detail=_("MFA method is not allowed by account policy"))
        if not user.otp_secret_key:
            return ApiResponse(code=1001, detail=_("Please start binding first"))

        serializer = OtpBindConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        block = MFABlockUtils(user.username, get_request_ip(request))
        if block.is_block():
            return ApiResponse(code=1001, detail=_("Too many failures, the account has been locked"))
        ok, msg = OtpBackend(user).check_code(serializer.validated_data["code"])
        if not ok:
            block.incr_failed_count()
            return ApiResponse(code=1002, detail=msg)
        block.clean_failed_count()

        user.mfa_level = get_user_model().MFALevelChoices.ENABLED
        user.save(update_fields=["mfa_level"])
        return ApiResponse(detail=_("Login MFA enabled"))

    @extend_schema(request=OtpBindConfirmSerializer, responses=get_default_response_schema())
    @action(methods=["post"], detail=False, url_path="test", serializer_class=OtpBindConfirmSerializer)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def test(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """校验动态码

        不改变任何状态，失败计入防爆破锁定

        供关闭登录二次验证后自检密钥可用性（换设备 / 手机时间漂移场景），
        避免重新开启时才发现码不对而连续失败触发锁定。
        刻意不走 ``check_code`` 的防重放占位：自检的产品语义就是「先试一个码、
        确认可用后马上拿同一个码去 open」——占位会把这个引导流程打断。
        """
        user = request.user
        if not user.otp_secret_key:
            return ApiResponse(code=1001, detail=_("OTP is not bound"))

        serializer = OtpBindConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        block = MFABlockUtils(user.username, get_request_ip(request))
        if block.is_block():
            return ApiResponse(code=1001, detail=_("Too many failures, the account has been locked"))
        if not OtpBackend.verify_code(user.otp_secret_key, serializer.validated_data["code"]):
            block.incr_failed_count()
            return ApiResponse(code=1002, detail=_("The OTP verification code is incorrect"))
        block.clean_failed_count()
        return ApiResponse(detail=_("Verification successful"))

    @extend_schema(responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="disable",
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def disable(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """解绑 OTP

        敏感操作：需先通过二次验证，未验证时返回 412

        恢复码随解绑一并作废——它是当前 OTP 密钥的配套自救凭据，密钥不在即无意义。
        """
        user = request.user
        if not user.otp_secret_key:
            return ApiResponse(code=1001, detail=_("OTP is not bound"))
        user.otp_secret_key = ""
        user.mfa_level = get_user_model().MFALevelChoices.DISABLED
        user.save(update_fields=["otp_secret_key", "mfa_level"])
        recovery.clear_codes(user)
        UserConfirmStateCache(user).clear()
        return ApiResponse(detail=_("OTP unbinding successful"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="recovery-codes")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def recovery_codes(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """查询剩余恢复码数量（未用数；不回显任何码面）"""
        return ApiResponse(data={"remaining": recovery.remaining_count(request.user)})

    @extend_schema(responses=get_default_response_schema())
    @action(  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
        methods=["post"],
        detail=False,
        url_path="recovery-codes/regenerate",
        permission_classes=[IsAuthenticated, UserConfirmation.require(ConfirmType.PASSWORD)],
    )
    def regenerate_recovery_codes(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """重新生成恢复码

        敏感操作：需先通过密码二次验证，未验证时返回 412

        旧码整批作废，新码明文仅本次响应内出现一次。
        """
        user = request.user
        if not user.otp_secret_key:
            return ApiResponse(code=1001, detail=_("OTP is not bound"))
        codes = recovery.generate_codes(user)
        return ApiResponse(data={"recovery_codes": codes}, detail=_("Recovery codes have been regenerated"))
