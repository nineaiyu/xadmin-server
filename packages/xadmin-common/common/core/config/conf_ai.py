#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""系统配置缓存：AI 配额域（自 system_conf.py 按域拆出）。

配额键由 ``ai/services/assistant/ai_usage.py`` 读取；在此登记属性后
``SysConfig.AI_QUOTA_*`` 走正常契约读取，不再触发「未注册键」告警。
"""

from typing import Any

from common.injection import get_server_config

from .base import ConfigCacheBase


class AiConfMixin(ConfigCacheBase):
    """AI 用量与并发配额（0 = 不限）。"""

    @property
    def AI_QUOTA_USER_DAILY_CALLS(self) -> Any:
        """每用户每日调用配额（0 = 不限）"""
        return self.get_value("AI_QUOTA_USER_DAILY_CALLS", get_server_config().AI_QUOTA_USER_DAILY_CALLS)

    @property
    def AI_QUOTA_USER_DAILY_TOKENS(self) -> Any:
        """每用户每日 Token 配额（0 = 不限）"""
        return self.get_value("AI_QUOTA_USER_DAILY_TOKENS", get_server_config().AI_QUOTA_USER_DAILY_TOKENS)

    @property
    def AI_QUOTA_MAX_CONCURRENT_STREAMS(self) -> Any:
        """全局并发流式上限（0 = 不限）"""
        return self.get_value("AI_QUOTA_MAX_CONCURRENT_STREAMS", get_server_config().AI_QUOTA_MAX_CONCURRENT_STREAMS)
