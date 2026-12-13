# -*- coding: utf-8 -*-
"""短信发送日志：手机号与模板参数（含验证码）不得明文落 INFO 日志。"""

import logging
from types import SimpleNamespace

import pytest
from rest_framework.exceptions import APIException
from Tea.exceptions import UnretryableException

from integrations.sdk.sms.alibaba import AlibabaSMS


def test_alibaba_sms_log_masks_phone_and_code(caplog):
    client = object.__new__(AlibabaSMS)
    client.client = SimpleNamespace(send_sms=lambda request: SimpleNamespace(body=SimpleNamespace(code="OK")))

    with caplog.at_level(logging.INFO, logger="xadmin.integrations.sdk.sms.alibaba"):
        client.send_sms(["13800138000"], "sign-name", "SMS_1", {"code": "123456"})

    text = caplog.text
    assert "13800138000" not in text
    assert "123456" not in text
    assert "param_keys" in text


def test_alibaba_sms_transport_error_log_masks_phone_and_code(caplog):
    """传输失败日志同样不得带手机号/验证码。

    回归：SDK 把内部异常 repr 塞进 ``TeaException.message``，而 requests 的异常文本
    含完整请求 URL（RPC 参数里就是 PhoneNumbers 与 TemplateParam=验证码）；原样记录
    message 会让每次发送失败都在 WARNING 日志里留下手机号与验证码明文。
    """
    phone, code = "13800138000", "123456"
    url = f"/?PhoneNumbers={phone}&SignName=sign-name&TemplateParam=%7B%22code%22%3A+%22{code}%22%7D"
    cause = RuntimeError(f"HTTPConnectionPool(host='dysmsapi.aliyuncs.com'): Max retries exceeded with url: {url}")
    transport_error = UnretryableException(request=None, ex=cause)

    def _raise(request):
        raise transport_error

    client = object.__new__(AlibabaSMS)
    client.client = SimpleNamespace(send_sms=_raise)

    with caplog.at_level(logging.WARNING, logger="xadmin.integrations.sdk.sms.alibaba"):
        with pytest.raises(APIException):
            client.send_sms([phone], "sign-name", "SMS_1", {"code": code})

    text = caplog.text
    assert phone not in text
    assert code not in text
    assert "transport error" in text
