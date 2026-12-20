#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : sms
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from common.contracts import CodeError, CodeExpired, CodeSendOverRate
from common.core.package.availability import is_package_enabled
from common.utils.verify_code import SendAndVerifyCodeUtil, VerifyCodeSenderNotRegistered
from mfa.backends.base import BaseMFA
from mfa.const import ConfirmType


class SmsBackend(BaseMFA):
    """短信验证码验证（挑战型：服务端先下发验证码）"""

    name = "sms"
    display_name = _("SMS verification code")
    placeholder = _("Please enter the SMS verification code")
    challenge_required = True
    confirm_level = ConfirmType.MFA

    @classmethod
    def global_enabled(cls) -> bool:
        return (
            "sms" in settings.SECURITY_MFA_CONFIRM_BACKENDS
            and settings.SMS_ENABLED
            and is_package_enabled("integrations")
        )

    def is_active(self) -> bool:
        return bool(self.user.phone)

    def send_challenge(self) -> tuple[bool, Any]:
        if not is_package_enabled("integrations"):
            return False, str(_("SMS service component is not installed"))
        try:
            SendAndVerifyCodeUtil(self.user.phone, backend="sms").gen_and_send_async()
        except CodeSendOverRate as e:
            return False, str(e.detail)
        except VerifyCodeSenderNotRegistered:
            # 集成包未装配时验证码发送实现未注册：按可读业务错误返回，不把内部异常抛出视图
            return False, str(_("SMS service component is not installed"))
        return True, ""

    def check_code(self, code: str) -> tuple[bool, Any]:
        try:
            SendAndVerifyCodeUtil(self.user.phone, backend="sms").verify(code)
        except CodeExpired:
            return False, str(CodeExpired.default_detail)
        except CodeError:
            return False, str(CodeError.default_detail)
        return True, ""
