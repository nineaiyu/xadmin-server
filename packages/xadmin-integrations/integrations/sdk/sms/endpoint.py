#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : endpoint
# author : ly_13
# date : 8/6/2024
import importlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, cast

from django.conf import settings
from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException

from common.utils import get_logger

from .base import BaseSMSClient

logger = get_logger(__name__)


class BACKENDS(TextChoices):
    ALIBABA = "alibaba", _("Alibaba cloud")


@dataclass(frozen=True)
class SmsProviderSpec:
    """短信供应商注册项：枚举值 → 实现模块（模块须暴露 ``client`` 客户端类）。

    ``client`` 必须实现 :class:`BaseSMSClient` 协议（``new_from_settings`` /
    ``send_sms`` / ``need_pre_check``）；新增供应商 = 加一条注册项 + 一个模块。
    """

    code: str
    module: str


SMS_PROVIDERS = (SmsProviderSpec("alibaba", "alibaba"),)
PROVIDER_SPECS = {spec.code: spec for spec in SMS_PROVIDERS}


def load_sms_provider(category: str) -> Any:
    """按供应商枚举值加载实现模块（模块须暴露 ``client`` 客户端类）。"""
    spec = PROVIDER_SPECS.get(str(category))
    if spec is None:
        raise APIException(code="sms_provider_not_support", detail=_("SMS provider not support: {}").format(category))
    return importlib.import_module(f".{spec.module}", __package__)


def _load_provider(spec: SmsProviderSpec) -> BaseSMSClient:
    """按注册表加载供应商客户端，并校验协议方法齐全。"""
    m = importlib.import_module(f".{spec.module}", __package__)
    client_cls = getattr(m, "client", None)
    if client_cls is None or not all(
        callable(getattr(client_cls, name, None)) for name in ("new_from_settings", "send_sms", "need_pre_check")
    ):
        raise APIException(
            code="sms_provider_invalid",
            detail=_("SMS provider implementation invalid: {}").format(spec.code),
        )
    return cast(BaseSMSClient, client_cls.new_from_settings())


class SMS:
    client: BaseSMSClient

    def __init__(self, backend: Any = None) -> None:
        backend = backend or settings.SMS_BACKEND
        if backend not in BACKENDS:  # type: ignore[attr-defined]  # TextChoices 元类实现 __contains__，stub 未覆盖
            raise APIException(
                code="sms_provider_not_support", detail=_("SMS provider not support: {}").format(backend)
            )
        spec = PROVIDER_SPECS.get(str(backend))
        if spec is None:
            raise APIException(
                code="sms_provider_not_support", detail=_("SMS provider not support: {}").format(backend)
            )
        self.client = _load_provider(spec)

    def send_sms(
        self,
        phone_numbers: list[str],
        sign_name: str,
        template_code: str,
        template_param: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        return self.client.send_sms(
            phone_numbers=phone_numbers,
            sign_name=sign_name,
            template_code=template_code,
            template_param=template_param,
            **kwargs,
        )

    def send_verify_code(self, phone_number: str, code: str) -> Any:
        prefix = getattr(self.client, "SIGN_AND_TMPL_SETTING_FIELD_PREFIX", "")
        sign_name = getattr(settings, f"{prefix}_VERIFY_SIGN_NAME", None)
        template_code = getattr(settings, f"{prefix}_VERIFY_TEMPLATE_CODE", None)

        if self.client.need_pre_check() and not (sign_name and template_code):
            raise APIException(
                code="verify_code_sign_tmpl_invalid", detail=_("SMS verification code signature or template invalid")
            )
        return self.send_sms([phone_number], sign_name or "", template_code or "", OrderedDict(code=code))


def send_verify_code(phone_number: str, code: str) -> Any:
    """验证码短信发送入口：供框架层验证码编排注册回调，避免框架层直接依赖本域。"""
    return SMS().send_verify_code(phone_number, code)
