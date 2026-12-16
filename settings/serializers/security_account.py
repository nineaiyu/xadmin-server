#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""注册 / 重置密码 / 绑定邮箱 / 绑定手机 / IP 拦截 / 验证码设置序列化器。

自 settings/serializers/security.py 平移；对外的既有导入面
（settings.serializers.security）经该模块再导出保持不变。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from settings.serializers.contract import SettingSaveContractMixin, effective_value


class SecurityRegisterAuthSerializer(SettingSaveContractMixin, serializers.Serializer):
    SECURITY_REGISTER_ACCESS_ENABLED = serializers.BooleanField(
        required=False, default=True, label=_("Register enable"), help_text=_("Enable register for user")
    )
    SECURITY_REGISTER_CAPTCHA_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Register captcha"),
        help_text=_("Enable captcha to prevent robot register"),
    )

    SECURITY_REGISTER_ENCRYPTED_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Register encrypted"),
        help_text=_("Enable encryption to prevent information leakage"),
    )

    SECURITY_REGISTER_TEMP_TOKEN_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Register temp token"),
        help_text=_("Enable temporary tokens to prevent attacks"),
    )

    SECURITY_REGISTER_BY_EMAIL_ENABLED = serializers.BooleanField(
        required=False, default=True, label=_("Register by email"), help_text=_("Enable send email verify code to user")
    )

    SECURITY_REGISTER_BY_SMS_ENABLED = serializers.BooleanField(
        required=False, default=False, label=_("Register by sms"), help_text=_("Enable send sms verify code to user")
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # 组合约束：注册流程必须经邮箱/短信验证码完成，通道全关 = 流程走不通
        # （与 settings.services 注册诊断「requires at least one available channel」同口径）
        if effective_value(self, "SECURITY_REGISTER_ACCESS_ENABLED", attrs, True) and not any(
            effective_value(self, name, attrs, default)
            for name, default in (
                ("SECURITY_REGISTER_BY_EMAIL_ENABLED", True),
                ("SECURITY_REGISTER_BY_SMS_ENABLED", False),
            )
        ):
            raise serializers.ValidationError(_("Register requires at least one verify code channel (email or sms)"))
        return attrs


class SecurityResetPasswordAuthSerializer(SettingSaveContractMixin, serializers.Serializer):
    SECURITY_RESET_PASSWORD_ACCESS_ENABLED = serializers.BooleanField(
        required=False, default=True, label=_("Reset password enable"), help_text=_("Enable reset password for user")
    )
    SECURITY_RESET_PASSWORD_CAPTCHA_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Reset password captcha"),
        help_text=_("Enable captcha to prevent robot reset password"),
    )

    SECURITY_RESET_PASSWORD_ENCRYPTED_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Reset password encrypted"),
        help_text=_("Enable encryption to prevent information leakage"),
    )

    SECURITY_RESET_PASSWORD_TEMP_TOKEN_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Reset password temp token"),
        help_text=_("Enable temporary tokens to prevent attacks"),
    )

    SECURITY_RESET_PASSWORD_BY_EMAIL_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Reset password by email"),
        help_text=_("Enable send email verify code to user"),
    )

    SECURITY_RESET_PASSWORD_BY_SMS_ENABLED = serializers.BooleanField(
        required=False,
        default=False,
        label=_("Reset password by sms"),
        help_text=_("Enable send sms verify code to user"),
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # 组合约束：找回密码必须经邮箱/短信验证码完成，通道全关 = 流程走不通
        if effective_value(self, "SECURITY_RESET_PASSWORD_ACCESS_ENABLED", attrs, True) and not any(
            effective_value(self, name, attrs, default)
            for name, default in (
                ("SECURITY_RESET_PASSWORD_BY_EMAIL_ENABLED", True),
                ("SECURITY_RESET_PASSWORD_BY_SMS_ENABLED", False),
            )
        ):
            raise serializers.ValidationError(
                _("Reset password requires at least one verify code channel (email or sms)")
            )
        return attrs


class SecurityBindEmailAuthSerializer(SettingSaveContractMixin, serializers.Serializer):
    SECURITY_BIND_EMAIL_ACCESS_ENABLED = serializers.BooleanField(
        required=False, default=False, label=_("Bind email enable"), help_text=_("Enable bind email for user")
    )
    SECURITY_BIND_EMAIL_CAPTCHA_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Bind email captcha"),
        help_text=_("Enable captcha to prevent robot bind email"),
    )

    SECURITY_BIND_EMAIL_TEMP_TOKEN_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Bind email temp token"),
        help_text=_("Enable temporary tokens to prevent attacks"),
    )

    SECURITY_BIND_EMAIL_ENCRYPTED_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Bind email encrypted"),
        help_text=_("Enable encryption to prevent information leakage"),
    )


class SecurityBindPhoneAuthSerializer(SettingSaveContractMixin, serializers.Serializer):
    # 字段名即 Setting 行名与运行时 settings 键（verify_code.py 按 SECURITY_BIND_PHONE_* 消费），
    # 不得复用 EMAIL 前缀，否则手机页签会读写邮箱配置（2026-10 修复）
    SECURITY_BIND_PHONE_ACCESS_ENABLED = serializers.BooleanField(
        required=False, default=False, label=_("Bind phone enable"), help_text=_("Enable bind phone for user")
    )
    SECURITY_BIND_PHONE_CAPTCHA_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Bind phone captcha"),
        help_text=_("Enable captcha to prevent robot bind phone"),
    )

    SECURITY_BIND_PHONE_TEMP_TOKEN_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Bind phone temp token"),
        help_text=_("Enable temporary tokens to prevent attacks"),
    )

    SECURITY_BIND_PHONE_ENCRYPTED_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Bind phone encrypted"),
        help_text=_("Enable encryption to prevent information leakage"),
    )


class SecurityBlockIPSerializer(serializers.Serializer):
    pk = serializers.CharField(required=False, label=_("ID"))
    ip = serializers.CharField(max_length=1024, required=False, allow_blank=True, label=_("Block IP"))
    created_time = serializers.DateTimeField(label=_("Created time"))

    class Meta:
        # pk 是整数串内部标识，不作为列表列展示（前端 selection 仍可用行数据）
        table_fields = ["ip", "created_time"]


class SecurityVerifyCodeSerializer(SettingSaveContractMixin, serializers.Serializer):
    VERIFY_CODE_TTL = serializers.IntegerField(
        min_value=5,
        max_value=60 * 60 * 10,
        label=_("Verify code TTL (second)"),
        help_text=_("Verify code expiration time"),
    )

    VERIFY_CODE_LIMIT = serializers.IntegerField(
        min_value=5,
        max_value=60 * 60 * 10,
        label=_("Verify code rate (second)"),
        help_text=_("Verify code send rate limit"),
    )

    VERIFY_CODE_LENGTH = serializers.IntegerField(
        default=6,
        min_value=4,
        max_value=16,
        label=_("Code length"),
        help_text=_("Length of the sent verification code"),
    )

    VERIFY_CODE_UPPER_CASE = serializers.BooleanField(required=False, label=_("Uppercase"))

    VERIFY_CODE_LOWER_CASE = serializers.BooleanField(required=False, label=_("Lowercase"))

    VERIFY_CODE_DIGIT_CASE = serializers.BooleanField(required=False, label=_("Digits"))

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # 组合约束（跨字段组合约束）：字符集三项全关会让 random_string 抛 ValueError，
        # 邮箱/短信验证码、注册、找回密码、MFA 邮件挑战全部 500——保存期直接拒绝。
        # 未提交键回落运行时当前值：PATCH 单关最后一项时同样能拦住。
        if not any(
            effective_value(self, name, attrs, default)
            for name, default in (
                ("VERIFY_CODE_UPPER_CASE", False),
                ("VERIFY_CODE_LOWER_CASE", False),
                ("VERIFY_CODE_DIGIT_CASE", True),
            )
        ):
            raise serializers.ValidationError(
                _("Verify code charset requires at least one of uppercase, lowercase or digits")
            )
        return attrs
