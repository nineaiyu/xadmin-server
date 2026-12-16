#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""验证码设置序列化器：总配置 / 图片验证码 / 交互式验证码三类。

与短信设置同构：总配置负责全局开关与验证码类型选择，各类型分页签只暴露
自己的参数；后续新增验证码类型时，新增一个 Serializer + ViewSet + 前端页签即可。

按题型 / 职责拆分的实现在同级模块里，本模块保留总配置与图片验证码，并再导出
全部名字——``settings.serializers.security`` 等既有导入路径不受影响：

- ``security_captcha_interactive``：交互式验证码设置与预览契约；
- ``security_captcha_risk``：风险策略设置。
"""

from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.core.fields import ColorField
from settings.serializers.contract import SettingSaveContractMixin


class SecurityCaptchaGeneralSerializer(SettingSaveContractMixin, serializers.Serializer):
    CAPTCHA_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Enable captcha"),
        help_text=_("Global switch: when disabled, no scene requires a captcha"),
    )


class SecurityCaptchaCodeSerializer(SettingSaveContractMixin, serializers.Serializer):
    class ChallengeChoices(TextChoices):
        RANDOM_CHAR = "captcha.helpers.random_char_challenge", _("Random char")
        MATH_CHALLENGE = "captcha.helpers.math_challenge", _("Math challenge")

    class NoiseFunctionsChoices(TextChoices):
        FUNCTION_NULL = "captcha.helpers.noise_null", _("Noise function null")
        FUNCTION_ARCS = "captcha.helpers.noise_arcs", _("Noise function arcs")
        FUNCTION_DOTS = "captcha.helpers.noise_dots", _("Noise function dots")

    CAPTCHA_CHALLENGE_FUNCT = serializers.ChoiceField(
        choices=ChallengeChoices.choices,
        default=ChallengeChoices.MATH_CHALLENGE,
        label=_("Challenge generator"),
        help_text=_("Image verification code generation mode"),
    )

    CAPTCHA_LENGTH = serializers.IntegerField(
        default=4, min_value=2, max_value=16, label=_("Captcha code length"), help_text=_("Length of the captcha code")
    )

    CAPTCHA_FONT_SIZE = serializers.IntegerField(
        default=26,
        min_value=10,
        max_value=50,
        label=_("Captcha font size"),
        help_text=_("Font size of the captcha code"),
    )

    CAPTCHA_BACKGROUND_COLOR = ColorField(max_length=256, required=True, label=_("Captcha background color"))
    CAPTCHA_FOREGROUND_COLOR = ColorField(max_length=256, required=True, label=_("Captcha foreground color"))

    CAPTCHA_NOISE_FUNCTIONS = serializers.MultipleChoiceField(
        label=_("Noise functions"),
        default=[
            NoiseFunctionsChoices.FUNCTION_ARCS,
            NoiseFunctionsChoices.FUNCTION_DOTS,
        ],
        choices=NoiseFunctionsChoices.choices,
    )


class CaptchaImagePreviewDataSerializer(serializers.Serializer):
    image = serializers.CharField(label=_("Preview image"))
    length = serializers.IntegerField(label=_("Answer length"))


class CaptchaImagePreviewResponseSerializer(serializers.Serializer):
    code = serializers.IntegerField(label=_("Business code"))
    detail = serializers.CharField(required=False, label=_("Detail"))
    data = CaptchaImagePreviewDataSerializer()


# 交互式 / 风险策略序列化器拆分至同级模块（文件行数门禁），此处再导出保持既有导入面
from settings.serializers.security_captcha_interactive import (  # noqa: F401 显式再导出（no_implicit_reexport）
    CaptchaInteractivePreviewDataSerializer as CaptchaInteractivePreviewDataSerializer,
)
from settings.serializers.security_captcha_interactive import (
    CaptchaInteractivePreviewInSerializer as CaptchaInteractivePreviewInSerializer,
)
from settings.serializers.security_captcha_interactive import (
    CaptchaInteractivePreviewResponseSerializer as CaptchaInteractivePreviewResponseSerializer,
)
from settings.serializers.security_captcha_interactive import (
    SecurityCaptchaInteractiveSerializer as SecurityCaptchaInteractiveSerializer,
)
from settings.serializers.security_captcha_risk import (  # noqa: F401 显式再导出（no_implicit_reexport）
    SecurityCaptchaRiskSerializer as SecurityCaptchaRiskSerializer,
)

__all__ = [
    "CaptchaImagePreviewDataSerializer",
    "CaptchaImagePreviewResponseSerializer",
    "CaptchaInteractivePreviewDataSerializer",
    "CaptchaInteractivePreviewInSerializer",
    "CaptchaInteractivePreviewResponseSerializer",
    "SecurityCaptchaCodeSerializer",
    "SecurityCaptchaGeneralSerializer",
    "SecurityCaptchaInteractiveSerializer",
    "SecurityCaptchaRiskSerializer",
]
