#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""交互式验证码设置序列化器与预览契约（自 settings/serializers/security_captcha.py 平移）。

对外的既有导入面（settings.serializers.security_captcha）经该模块再导出保持不变。
"""

from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from captcha.contracts import CAPTCHA_TYPES
from settings.serializers.contract import SettingSaveContractMixin


class SecurityCaptchaInteractiveSerializer(SettingSaveContractMixin, serializers.Serializer):
    class InteractiveTypeChoices(TextChoices):
        IMAGE = "image", _("Image characters (fallback)")
        SLIDE = "slide", _("Slide puzzle")
        ROTATE = "rotate", _("Rotate upright")
        CLICK = "click", _("Word click")
        WORDORDER = "wordorder", _("Word order")
        ICON = "icon", _("Icon click")

    class ClickCharsetChoices(TextChoices):
        SIMPLIFIED = "simplified", _("Simplified Chinese characters")
        TRADITIONAL = "traditional", _("Traditional Chinese characters")
        MIXED = "mixed", _("Mixed simplified / traditional per challenge")
        ASCII = "ascii", _("Letters and digits")

    CAPTCHA_ENABLED_TYPES = serializers.MultipleChoiceField(
        choices=InteractiveTypeChoices.choices,
        required=False,
        default=["slide", "rotate", "click"],
        label=_("Enabled captcha types"),
        help_text=_("Challenge types eligible for random selection; image stays opt-in fallback"),
    )

    CAPTCHA_SLIDE_TOLERANCE = serializers.IntegerField(
        required=False,
        default=4,
        min_value=1,
        max_value=30,
        label=_("Slide tolerance (px)"),
    )

    CAPTCHA_ROTATE_TOLERANCE = serializers.IntegerField(
        required=False,
        default=4,
        min_value=1,
        max_value=30,
        label=_("Rotate tolerance (degree)"),
    )

    CAPTCHA_CLICK_RADIUS = serializers.IntegerField(
        required=False,
        default=20,
        min_value=5,
        max_value=80,
        label=_("Click hit radius (px)"),
    )

    CAPTCHA_CHALLENGE_TTL = serializers.IntegerField(
        required=False,
        default=120,
        min_value=30,
        max_value=600,
        label=_("Challenge validity (second)"),
    )

    CAPTCHA_TICKET_TTL = serializers.IntegerField(
        required=False,
        default=120,
        min_value=30,
        max_value=600,
        label=_("Captcha ticket validity (second)"),
    )

    CAPTCHA_MAX_ATTEMPTS = serializers.IntegerField(
        required=False,
        default=3,
        min_value=1,
        max_value=10,
        label=_("Max attempts per challenge"),
    )

    CAPTCHA_TRACK_CHECK_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Pointer track check"),
        help_text=_("Reject answers without a plausible pointer trajectory"),
    )

    CAPTCHA_SLIDE_SIZE = serializers.ListField(
        required=False,
        default=[320, 180],
        child=serializers.IntegerField(min_value=120, max_value=800),
        label=_("Slide background size (px)"),
    )

    CAPTCHA_ROTATE_SIZE = serializers.ListField(
        required=False,
        default=[240, 240],
        child=serializers.IntegerField(min_value=160, max_value=800),
        label=_("Rotate image size (px)"),
    )

    CAPTCHA_CLICK_CHARSET = serializers.ChoiceField(
        choices=ClickCharsetChoices.choices,
        required=False,
        default=ClickCharsetChoices.SIMPLIFIED,
        label=_("Click charset"),
    )

    CAPTCHA_BACKGROUND_PACK = serializers.CharField(
        required=False,
        allow_blank=True,
        default="builtin",
        max_length=64,
        label=_("Background pack"),
        help_text=_("builtin = bundled manifest (procedural when empty); procedural = disable photo pack"),
    )

    CAPTCHA_IMAGE_FALLBACK_ENABLED = serializers.BooleanField(
        required=False,
        default=True,
        label=_("Image captcha fallback"),
        help_text=_("Expose the image type as an accessibility fallback; it never enters the random pool"),
    )

    CAPTCHA_POW_FOR_IMAGE_FALLBACK = serializers.BooleanField(
        required=False,
        default=True,
        label=_("PoW for image fallback"),
        help_text=_("Require a low-difficulty PoW before accepting an image fallback challenge"),
    )

    @staticmethod
    def _validate_size(value: list[int]) -> list[int]:
        if len(value) != 2:
            raise serializers.ValidationError(_("Size must contain width and height"))
        return value

    def validate_CAPTCHA_SLIDE_SIZE(self, value: list[int]) -> list[int]:
        return self._validate_size(value)

    def validate_CAPTCHA_ROTATE_SIZE(self, value: list[int]) -> list[int]:
        return self._validate_size(value)


class CaptchaInteractivePreviewInSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=CAPTCHA_TYPES, required=False, label=_("Captcha type"))


class CaptchaInteractivePreviewDataSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=CAPTCHA_TYPES, label=_("Captcha type"))
    background = serializers.CharField(label=_("Background image"))
    piece = serializers.CharField(required=False, label=_("Puzzle piece"))
    tip = serializers.CharField(required=False, label=_("Click tip image"))
    width = serializers.IntegerField(required=False, label=_("Image width"))
    height = serializers.IntegerField(required=False, label=_("Image height"))
    piece_size = serializers.IntegerField(required=False, label=_("Piece size"))
    count = serializers.IntegerField(required=False, label=_("Click count"))


class CaptchaInteractivePreviewResponseSerializer(serializers.Serializer):
    code = serializers.IntegerField(label=_("Business code"))
    detail = serializers.CharField(required=False, label=_("Detail"))
    data = CaptchaInteractivePreviewDataSerializer()


__all__ = [
    "CaptchaInteractivePreviewDataSerializer",
    "CaptchaInteractivePreviewInSerializer",
    "CaptchaInteractivePreviewResponseSerializer",
    "SecurityCaptchaInteractiveSerializer",
]
