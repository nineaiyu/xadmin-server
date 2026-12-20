#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""外部服务接入域契约提供方模块。

同源再导出 ``integrations.sdk`` 的跨 app 消费面（``is`` 恒等，不复制实现）：
业务 app 一律经 ``common.contracts`` 按契约名消费，框架层门禁据此收口；
本模块只做符号转发，不访问数据库。
"""

from integrations.sdk.ai.async_chat import AsyncChatCompletionsClient as AsyncChatCompletionsClient
from integrations.sdk.ai.chat import AiSdkError as AiSdkError
from integrations.sdk.ai.chat import ChatCompletionsClient as ChatCompletionsClient
from integrations.sdk.ai.embeddings import EmbeddingClient as EmbeddingClient
from integrations.sdk.im.base import ImSdkError as ImSdkError
from integrations.sdk.im.dingtalk import DingTalkClient as DingTalkClient
from integrations.sdk.im.feishu import FeishuClient as FeishuClient
from integrations.sdk.im.wecom import WeComClient as WeComClient
from integrations.sdk.sms.endpoint import BACKENDS as SMS_BACKENDS
from integrations.sdk.sms.endpoint import SMS as SMS
from integrations.sdk.sms.endpoint import load_sms_provider as load_sms_provider
from integrations.sdk.sms.exceptions import CodeError as CodeError
from integrations.sdk.sms.exceptions import CodeExpired as CodeExpired
from integrations.sdk.sms.exceptions import CodeSendOverRate as CodeSendOverRate

__all__ = [
    "AiSdkError",
    "AsyncChatCompletionsClient",
    "ChatCompletionsClient",
    "CodeError",
    "CodeExpired",
    "CodeSendOverRate",
    "DingTalkClient",
    "EmbeddingClient",
    "FeishuClient",
    "ImSdkError",
    "SMS",
    "SMS_BACKENDS",
    "WeComClient",
    "load_sms_provider",
]
