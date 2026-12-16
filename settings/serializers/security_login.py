#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""密码规则 / 登录限制 / 登录认证设置序列化器（自 settings/serializers/security.py 平移）。

对外的既有导入面（settings.serializers.security）经该模块再导出保持不变。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.utils.ip import is_ip_address, is_ip_network, is_ip_segment
from settings.serializers.contract import SettingSaveContractMixin, effective_value


class SecurityPasswordRuleSerializer(SettingSaveContractMixin, serializers.Serializer):
    SECURITY_PASSWORD_MIN_LENGTH = serializers.IntegerField(
        min_value=6, max_value=30, required=True, label=_("Minimum length (User)")
    )
    SECURITY_ADMIN_USER_PASSWORD_MIN_LENGTH = serializers.IntegerField(
        min_value=6, max_value=30, required=True, label=_("Minimum length (Admin)")
    )
    SECURITY_PASSWORD_UPPER_CASE = serializers.BooleanField(required=False, label=_("Uppercase"))
    SECURITY_PASSWORD_LOWER_CASE = serializers.BooleanField(required=False, label=_("Lowercase"))
    SECURITY_PASSWORD_NUMBER = serializers.BooleanField(required=False, label=_("Digits"))
    SECURITY_PASSWORD_SPECIAL_CHAR = serializers.BooleanField(required=False, label=_("Special characters"))
    SECURITY_PASSWORD_HISTORY_COUNT = serializers.IntegerField(
        required=False,
        min_value=0,
        max_value=50,
        default=3,
        label=_("Password history count"),
        help_text=_("Recent passwords that cannot be reused (0 = disabled)"),
    )
    SECURITY_PASSWORD_EXPIRATION_DAYS = serializers.IntegerField(
        required=False,
        min_value=0,
        max_value=3650,
        default=90,
        label=_("Password expiration (days)"),
        help_text=_("Force password change after N days (0 = never)"),
    )
    SECURITY_PASSWORD_LEAK_CHECK_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Password leak check"),
        help_text=_("Reject passwords found in known breach corpora"),
    )


login_ip_limit_time_help_text = _(
    "If the user has failed to log in for a limited number of times, no login is allowed during this time interval."
)

ip_group_help_text = _(
    "With * indicating a match all. "
    "Such as: "
    "192.168.10.1, 192.168.1.0/24, 10.1.1.1-10.1.1.20, 2001:db8:2de::e13, 2001:db8:1a:1110::/64 "
)


def ip_group_child_validator(ip_group_child: str) -> None:
    is_valid = (
        ip_group_child == "*"
        or is_ip_address(ip_group_child)
        or is_ip_network(ip_group_child)
        or is_ip_segment(ip_group_child)
    )
    if not is_valid:
        error = _("IP address invalid: `{}`").format(ip_group_child)
        raise serializers.ValidationError(error)


class SecurityLoginLimitSerializer(SettingSaveContractMixin, serializers.Serializer):
    SECURITY_CHECK_DIFFERENT_CITY_LOGIN = serializers.BooleanField(
        required=False,
        label=_("Suspicious Login Verification"),
        help_text=_(
            "The system determines whether the login IP address belongs to a common login city. "
            "If the account is logged in from a common login city, the system sends a remote login reminder"
        ),
    )
    SECURITY_LOGIN_LIMIT_COUNT = serializers.IntegerField(
        min_value=3, max_value=99999, label=_("User login failures count")
    )
    SECURITY_LOGIN_LIMIT_TIME = serializers.IntegerField(
        min_value=5,
        max_value=99999,
        required=True,
        label=_("User login failure period (minute)"),
        help_text=login_ip_limit_time_help_text,
    )
    SECURITY_ABNORMAL_LOGIN_ALERT_ENABLED = serializers.BooleanField(
        required=False,
        label=_("New device login alert"),
        help_text=_(
            "When an account logs in with a new IP address or a new device (browser/system) "
            "compared to the recent login history, a site message and email reminder is sent"
        ),
    )
    SECURITY_LOGIN_BASELINE_DAYS = serializers.IntegerField(
        min_value=1,
        max_value=365,
        required=False,
        label=_("Login baseline window (days)"),
        help_text=_("The system compares the current login against the successful logins of the last N days"),
    )

    SECURITY_LOGIN_IP_LIMIT_COUNT = serializers.IntegerField(
        min_value=3, max_value=99999, label=_("IP login failures count")
    )
    SECURITY_LOGIN_IP_LIMIT_TIME = serializers.IntegerField(
        min_value=5,
        max_value=99999,
        required=True,
        label=_("IP login failure period (minute)"),
        help_text=login_ip_limit_time_help_text,
    )
    SECURITY_LOGIN_IP_WHITE_LIST = serializers.ListField(
        default=[],
        label=_("Login IP whitelist"),
        allow_empty=True,
        child=serializers.CharField(max_length=1024, validators=[ip_group_child_validator]),
        help_text=ip_group_help_text,
    )
    SECURITY_LOGIN_IP_BLACK_LIST = serializers.ListField(
        default=[],
        label=_("Login IP blacklist"),
        allow_empty=True,
        child=serializers.CharField(max_length=1024, validators=[ip_group_child_validator]),
        help_text=ip_group_help_text,
    )
    SECURITY_LOGIN_MAX_SESSIONS = serializers.IntegerField(
        required=False,
        min_value=0,
        max_value=100,
        default=0,
        label=_("Max concurrent sessions"),
        help_text=_("Kick the least recently active session beyond this limit (0 = unlimited)"),
    )


class SecurityLoginAuthSerializer(SettingSaveContractMixin, serializers.Serializer):
    SECURITY_LOGIN_ACCESS_ENABLED = serializers.BooleanField(
        required=False, default=True, label=_("Login enabled"), help_text=_("Enable login for user")
    )

    SECURITY_LOGIN_CAPTCHA_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Login captcha"),
        help_text=_("Enable captcha to prevent robot authentication"),
    )

    SECURITY_LOGIN_ENCRYPTED_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Login encrypted"),
        help_text=_("Enable encryption to prevent information leakage"),
    )

    SECURITY_LOGIN_TEMP_TOKEN_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Login temp token"),
        help_text=_("Enable temporary tokens to prevent attacks"),
    )

    SECURITY_TEMP_TOKEN_EXPIRE = serializers.IntegerField(
        min_value=60,
        max_value=60 * 60 * 24,
        default=600,
        label=_("Temp token validity period (second)"),
        help_text=_("Validity period of the temporary token used by login/register/reset/bind encryption handshakes"),
    )

    SECURITY_LOGIN_BY_EMAIL_ENABLED = serializers.BooleanField(
        required=False, default=True, label=_("Login by email"), help_text=_("Enable send email verify code to user")
    )

    SECURITY_LOGIN_BY_SMS_ENABLED = serializers.BooleanField(
        required=False, default=False, label=_("Login by sms"), help_text=_("Enable send sms verify code to user")
    )

    SECURITY_LOGIN_BY_BASIC_ENABLED = serializers.BooleanField(
        required=False, default=True, label=_("Login by basic"), help_text=_("Enable basic verify to user login")
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # 组合约束：登录入口开启时三种登录方式至少启用一项，否则登录页整体死页
        # （与 settings.services「实际生效状态」诊断同口径，保存期即拒绝）
        if effective_value(self, "SECURITY_LOGIN_ACCESS_ENABLED", attrs, True) and not any(
            effective_value(self, name, attrs, default)
            for name, default in (
                ("SECURITY_LOGIN_BY_BASIC_ENABLED", True),
                ("SECURITY_LOGIN_BY_EMAIL_ENABLED", True),
                ("SECURITY_LOGIN_BY_SMS_ENABLED", False),
            )
        ):
            raise serializers.ValidationError(_("Login requires at least one enabled method (basic, email or sms)"))
        return attrs
