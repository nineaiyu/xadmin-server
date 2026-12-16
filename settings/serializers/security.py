#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""安全设置序列化器门面：按设置域拆分后统一再导出。

实现按域落在同级模块：

- ``security_login``：密码规则 / 登录限制 / 登录认证；
- ``security_account``：注册 / 重置密码 / 绑定邮箱 / 绑定手机 / IP 拦截 / 验证码；
- ``security_mfa``：MFA 与资源监控阈值；
- ``security_captcha``：验证码总配置 / 图片 / 交互式 / 风险策略与预览。

本模块只做再导出，``settings.serializers.security`` 的既有导入路径与名字不变。
"""

from settings.serializers.security_account import (
    SecurityBindEmailAuthSerializer as SecurityBindEmailAuthSerializer,
)
from settings.serializers.security_account import (
    SecurityBindPhoneAuthSerializer as SecurityBindPhoneAuthSerializer,
)
from settings.serializers.security_account import (
    SecurityBlockIPSerializer as SecurityBlockIPSerializer,
)
from settings.serializers.security_account import (
    SecurityRegisterAuthSerializer as SecurityRegisterAuthSerializer,
)
from settings.serializers.security_account import (
    SecurityResetPasswordAuthSerializer as SecurityResetPasswordAuthSerializer,
)
from settings.serializers.security_account import (
    SecurityVerifyCodeSerializer as SecurityVerifyCodeSerializer,
)
from settings.serializers.security_captcha import (
    CaptchaImagePreviewResponseSerializer as CaptchaImagePreviewResponseSerializer,
)
from settings.serializers.security_captcha import (
    CaptchaInteractivePreviewInSerializer as CaptchaInteractivePreviewInSerializer,
)
from settings.serializers.security_captcha import (
    CaptchaInteractivePreviewResponseSerializer as CaptchaInteractivePreviewResponseSerializer,
)
from settings.serializers.security_captcha import (
    SecurityCaptchaCodeSerializer as SecurityCaptchaCodeSerializer,
)
from settings.serializers.security_captcha import (
    SecurityCaptchaGeneralSerializer as SecurityCaptchaGeneralSerializer,
)
from settings.serializers.security_captcha import (
    SecurityCaptchaInteractiveSerializer as SecurityCaptchaInteractiveSerializer,
)
from settings.serializers.security_captcha import (
    SecurityCaptchaRiskSerializer as SecurityCaptchaRiskSerializer,
)
from settings.serializers.security_login import (
    SecurityLoginAuthSerializer as SecurityLoginAuthSerializer,
)
from settings.serializers.security_login import (
    SecurityLoginLimitSerializer as SecurityLoginLimitSerializer,
)
from settings.serializers.security_login import (
    SecurityPasswordRuleSerializer as SecurityPasswordRuleSerializer,
)
from settings.serializers.security_login import (
    ip_group_child_validator as ip_group_child_validator,
)
from settings.serializers.security_login import (
    ip_group_help_text as ip_group_help_text,
)
from settings.serializers.security_login import (
    login_ip_limit_time_help_text as login_ip_limit_time_help_text,
)
from settings.serializers.security_mfa import (
    SecurityMFASerializer as SecurityMFASerializer,
)
from settings.serializers.security_mfa import (
    SecurityMonitorSerializer as SecurityMonitorSerializer,
)

__all__ = [
    "CaptchaImagePreviewResponseSerializer",
    "CaptchaInteractivePreviewInSerializer",
    "CaptchaInteractivePreviewResponseSerializer",
    "SecurityBindEmailAuthSerializer",
    "SecurityBindPhoneAuthSerializer",
    "SecurityBlockIPSerializer",
    "SecurityCaptchaCodeSerializer",
    "SecurityCaptchaGeneralSerializer",
    "SecurityCaptchaInteractiveSerializer",
    "SecurityCaptchaRiskSerializer",
    "SecurityLoginAuthSerializer",
    "SecurityLoginLimitSerializer",
    "SecurityMFASerializer",
    "SecurityMonitorSerializer",
    "SecurityPasswordRuleSerializer",
    "SecurityRegisterAuthSerializer",
    "SecurityResetPasswordAuthSerializer",
    "SecurityVerifyCodeSerializer",
    "ip_group_child_validator",
    "ip_group_help_text",
    "login_ip_limit_time_help_text",
]
