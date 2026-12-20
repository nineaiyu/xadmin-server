#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : alibaba
# author : ly_13
# date : 8/6/2024
import json
from typing import Any

from alibabacloud_dysmsapi20170525 import models as dysmsapi_20170525_models
from alibabacloud_dysmsapi20170525.client import Client as Dysmsapi20170525Client
from alibabacloud_tea_openapi import models as open_api_models
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException
from Tea.exceptions import TeaException

from common.utils import get_logger

from .base import BaseSMSClient

logger = get_logger(__name__)


class AlibabaSMS(BaseSMSClient):
    SIGN_AND_TMPL_SETTING_FIELD_PREFIX = "ALIBABA"

    @classmethod
    def new_from_settings(cls) -> "AlibabaSMS":
        return cls(access_key_id=settings.ALIBABA_ACCESS_KEY_ID, access_key_secret=settings.ALIBABA_ACCESS_KEY_SECRET)

    def __init__(self, access_key_id: str, access_key_secret: str):
        config = open_api_models.Config(
            # 您的AccessKey ID,
            access_key_id=access_key_id,
            # 您的AccessKey Secret,
            access_key_secret=access_key_secret,
        )
        # 访问的域名
        config.endpoint = "dysmsapi.aliyuncs.com"
        self.client = Dysmsapi20170525Client(config)

    def send_sms(
        self,
        phone_numbers: list[str],
        sign_name: str,
        template_code: str,
        template_param: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        phone_numbers_str = ",".join(phone_numbers)
        send_sms_request = dysmsapi_20170525_models.SendSmsRequest(
            phone_numbers=phone_numbers_str,
            sign_name=sign_name,
            template_code=template_code,
            template_param=json.dumps(template_param),
        )
        try:
            # 验证码/手机号不落日志：只记录收件数与模板，凭据参数键名脱敏
            logger.info(
                "Alibaba sms send: recipients=%s sign_name=%s template_code=%s param_keys=%s",
                len(phone_numbers),
                sign_name,
                template_code,
                sorted(template_param),
            )
            response = self.client.send_sms(send_sms_request)
            # 这里只判断是否成功，失败抛出异常
            if response.body.code != "OK":
                # 供应商原文只进日志（可含 requestId/内部描述），终端用户见固定文案
                # ——与 IM 侧 ImSdkError「message 面向日志」口径一致
                logger.warning("Alibaba sms rejected: code=%s message=%s", response.body.code, response.body.message)
                raise APIException(
                    detail=_("SMS sending failed, please try again later or contact the administrator"),
                    code=response.body.code,
                )
        except TeaException as e:
            if e.code == "SignatureDoesNotMatch":
                raise APIException(code=e.code, detail=_("Signature does not match")) from e
            # 传输失败时 SDK 的 message 是内部异常的 repr，内含完整请求 URL
            # （RPC 参数含 PhoneNumbers 与 TemplateParam=验证码），原文只可能进日志
            # 泄露手机号/验证码，故这里只记业务码与内部异常类型
            cause = getattr(e, "inner_exception", None) or e
            logger.warning("Alibaba sms transport error: code=%s cause=%s", e.code, type(cause).__name__)
            raise APIException(
                code=e.code,
                detail=_("SMS sending failed, please try again later or contact the administrator"),
            ) from e
        return response


client = AlibabaSMS
