#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : urls
# author : ly_13
# date : 6/6/2023
from rest_framework.routers import SimpleRouter

from common.core.package.availability import is_package_enabled
from common.core.routers import NoDetailRouter
from settings.views.basic import BasicSettingViewSet
from settings.views.block_ip import SecurityBlockIpViewSet
from settings.views.captcha_insight import SecurityCaptchaLogViewSet, SecurityCaptchaStatsViewSet
from settings.views.email import EmailServerSettingViewSet
from settings.views.notify_im import ImNotifySettingViewSet
from settings.views.notify_webhook import WebhookNotifySettingViewSet
from settings.views.oauth import OAuthProviderSettingViewSet
from settings.views.scim import ScimSettingViewSet
from settings.views.security import (
    SecurityBindEmailAuthViewSet,
    SecurityBindPhoneAuthViewSet,
    SecurityCaptchaCodeViewSet,
    SecurityCaptchaGeneralViewSet,
    SecurityCaptchaInteractiveViewSet,
    SecurityCaptchaRiskViewSet,
    SecurityLoginAuthViewSet,
    SecurityLoginLimitViewSet,
    SecurityMFAViewSet,
    SecurityMonitorViewSet,
    SecurityPasswordRuleViewSet,
    SecurityRegisterAuthViewSet,
    SecurityResetPasswordAuthViewSet,
    SecurityVerifyCodeViewSet,
)
from settings.views.settings import SettingViewSet
from settings.views.sms import SmsConfigViewSet, SmsSettingViewSet

app_name = "settings"

router = SimpleRouter(False)
no_detail_router = NoDetailRouter(False)

# 设置相关
no_detail_router.register("email", EmailServerSettingViewSet, basename="email-server")
# LDAP 设置路由随 ldap 官方包装配；包被 PACKAGE_DISABLE 摘除时不挂载（其余设置路由不变）
if is_package_enabled("ldap"):
    from ldap.urls import register_settings

    register_settings(no_detail_router)
no_detail_router.register("notify/im", ImNotifySettingViewSet, basename="notify-im")
no_detail_router.register("notify/webhook", WebhookNotifySettingViewSet, basename="notify-webhook")
no_detail_router.register("scim", ScimSettingViewSet, basename="scim-setting")
no_detail_router.register("oauth/providers", OAuthProviderSettingViewSet, basename="oauth-provider-setting")

no_detail_router.register("basic", BasicSettingViewSet, basename="basic")
no_detail_router.register("password", SecurityPasswordRuleViewSet, basename="security-password")
no_detail_router.register("verify", SecurityVerifyCodeViewSet, basename="verify-code")
no_detail_router.register("captcha/general", SecurityCaptchaGeneralViewSet, basename="captcha-general")
no_detail_router.register("captcha", SecurityCaptchaCodeViewSet, basename="captcha-code")
no_detail_router.register("captcha/interactive", SecurityCaptchaInteractiveViewSet, basename="captcha-interactive")
no_detail_router.register("captcha/risk", SecurityCaptchaRiskViewSet, basename="captcha-risk")

# 观测面是集合 / 聚合端点（list 语义），走标准 router 而不是 NoDetailRouter
router.register("captcha/log", SecurityCaptchaLogViewSet, basename="captcha-log")
router.register("captcha/stats", SecurityCaptchaStatsViewSet, basename="captcha-stats")

no_detail_router.register("login/limit", SecurityLoginLimitViewSet, basename="security-login-limit")
no_detail_router.register("login/auth", SecurityLoginAuthViewSet, basename="security-login-auth")

no_detail_router.register("register/auth", SecurityRegisterAuthViewSet, basename="security-register-auth")
no_detail_router.register("reset/auth", SecurityResetPasswordAuthViewSet, basename="security-reset-auth")
no_detail_router.register("bind/email", SecurityBindEmailAuthViewSet, basename="security-bind-email-auth")
no_detail_router.register("bind/phone", SecurityBindPhoneAuthViewSet, basename="security-bind-phone-auth")

no_detail_router.register("mfa/auth", SecurityMFAViewSet, basename="security-mfa-auth")
no_detail_router.register("monitor/auth", SecurityMonitorViewSet, basename="security-monitor-auth")

no_detail_router.register("sms", SmsSettingViewSet, basename="sms-settings")

router.register("ip/block", SecurityBlockIpViewSet, basename="ip-block")
router.register("setting", SettingViewSet, basename="setting")

no_detail_router.register("sms/config", SmsConfigViewSet, basename="sms-config")

urlpatterns = no_detail_router.urls + router.urls
