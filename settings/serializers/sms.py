#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : sms
# author : ly_13
# date : 8/6/2024
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.contracts import SMS_BACKENDS as BACKENDS
from common.core.fields import PhoneField
from common.core.response.validators import PhoneValidator
from settings.serializers.contract import SettingSaveContractMixin


def _sms_backend_field() -> serializers.ChoiceField:
    """构建短信服务商选择字段：组件被摘除（空枚举）时缺省值降级为 None 并允许空值。"""
    choices = list(BACKENDS.choices)
    default = BACKENDS.ALIBABA
    return serializers.ChoiceField(
        choices=choices,
        default=default,
        allow_null=default is None,
        label=_("Provider"),
        help_text=_("Short Message Service (SMS) provider or protocol"),
    )


class SMSSettingSerializer(SettingSaveContractMixin, serializers.Serializer):
    SMS_ENABLED = serializers.BooleanField(
        default=False, label=_("SMS"), help_text=_("Enable Short Message Service (SMS)")
    )
    SMS_BACKEND = _sms_backend_field()


class BaseSMSSettingSerializer(SettingSaveContractMixin, serializers.Serializer):
    PREFIX_TITLE = _("SMS")

    SMS_TEST_PHONE = PhoneField(
        validators=[PhoneValidator()],
        required=False,
        allow_blank=True,
        allow_null=True,
        label=_("Phone"),
        help_text=_("The phone is used for testing the SMS server's connectivity"),
    )


class AlibabaSMSSettingSerializer(BaseSMSSettingSerializer):
    ALIBABA_ACCESS_KEY_ID = serializers.CharField(max_length=256, required=True, label=_("Access Key ID"))
    ALIBABA_ACCESS_KEY_SECRET = serializers.CharField(
        max_length=256, required=False, allow_blank=True, label=_("Access Key Secret"), write_only=True
    )
    ALIBABA_VERIFY_SIGN_NAME = serializers.CharField(max_length=256, required=True, label=_("Signature"))
    ALIBABA_VERIFY_TEMPLATE_CODE = serializers.CharField(max_length=256, required=True, label=_("Template code"))


class SMSBackendSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=256, required=True, label=_("Name"))
    label = serializers.CharField(max_length=256, required=True, label=_("Label"))
