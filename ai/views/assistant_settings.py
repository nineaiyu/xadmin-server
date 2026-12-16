#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 助手配置视图（自 assistant.py 拆分，URL / 权限点 / 行为不变）。

与邮件/LDAP 配置视图同构：``create`` 即连接测试（按表单当前值真实 ping LLM），
未提交字段按「激活档案 → Setting」逐项兜底；异常原文只进日志、不回传客户端。
助手业务动作仍在 ``assistant.py`` 与其 mixin（仅行数门禁）。
"""

from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from common.core.response import ApiResponse
from common.core.throttle import AiThrottleMixin
from common.utils import get_logger
from common.utils.outbound import OutboundBlocked, outbound_allowed_hosts, validate_outbound_config_url
from integrations.sdk.ai.chat import AiSdkError, ChatCompletionsClient
from settings.services import AiAssistantSettingSerializer, BaseSettingViewSet

logger = get_logger(__name__)


class AiAssistantSettingViewSet(AiThrottleMixin, BaseSettingViewSet):
    """AI 助手配置与连接测试"""

    serializer_class = AiAssistantSettingSerializer
    category = "ai"

    #: 连接测试（create）会真实 ping LLM：按管理类重操作限流
    ai_admin_actions = ("create",)

    @staticmethod
    def _test_credentials(data: dict[str, Any]) -> dict[str, Any]:
        """连接测试凭据：表单值 → 激活档案 → Setting 逐项兜底。

        不直接走 ``ai_credentials()``（档案优先）：已有激活档案时表单值会被完全
        忽略——用户在配置页填了新地址点「测试连接」，实际测的却是档案，结果误导。
        未提交的字段仍按「档案 → Setting」兜底，保持部分填写可测。
        """
        from ai.services.assistant.ai import active_profile

        profile = active_profile()

        def pick(form_key: str, profile_attr: str) -> Any:
            value = data.get(form_key)
            if value not in (None, ""):
                return value
            if profile is not None:
                value = getattr(profile, profile_attr, None)
                if value not in (None, ""):
                    return value
            return getattr(settings, form_key, None)

        api_key = ""
        if data.get("AI_API_KEY"):
            api_key = str(data["AI_API_KEY"])
        elif profile is not None:
            api_key = profile.api_key_plain
        if not api_key:
            api_key = str(getattr(settings, "AI_API_KEY", "") or "")
        return {
            "base_url": pick("AI_BASE_URL", "base_url"),
            "api_key": api_key,
            "model": pick("AI_MODEL", "model"),
            "timeout": pick("AI_TIMEOUT", "timeout"),
            "max_retries": 0,
        }

    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """测试{cls}

        按表单当前值实际 ping 一次 LLM（表单缺省项按档案/Setting 兜底）
        """
        serializer = self.get_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        # 不用 dict(request.data)：表单/多值请求体（MultiValueDict）经 dict() 后标量会变成
        # 单元素列表，``str()`` 得到 "['https://…']"，连接测试被误判为非法地址
        creds = self._test_credentials(request.data)
        if not creds["base_url"]:
            return ApiResponse(code=1001, detail=_("Base URL is required"))
        if not (creds["api_key"] and creds["model"]):
            return ApiResponse(code=1001, detail=_("API Key and model are required"))
        # 出站守卫：解析后的 base_url（表单 / 档案 / Setting 兜底、含存量值）
        # 统一过私网拦截，与档案序列化器同口径——测试连接不得成为内网探测通道
        try:
            validate_outbound_config_url(
                str(creds["base_url"]),
                allowed_hosts=outbound_allowed_hosts(),
                scheme_message=_(
                    "Base URL must use https (http is allowed for loopback or OUTBOUND_ALLOWED_HOSTS targets)"
                ),
            )
        except OutboundBlocked as exc:
            return ApiResponse(code=1001, detail="; ".join(str(item) for item in exc.messages))
        try:
            client = ChatCompletionsClient(creds)
            client.chat([{"role": "user", "content": "ping"}])
        except AiSdkError as exc:
            logger.warning("AI connection test rejected: %s", exc)
            return ApiResponse(code=1002, detail=_("AI connection test failed, please check the configuration"))
        except Exception:  # noqa: BLE001 测试入口兜底
            # 异常原文可能含 SQL / 内部路径 / 连接串：只进日志，不回传客户端
            # （与 ai_api_actions 内部 dispatch 的兜底口径一致）
            logger.warning("AI connection test unexpected error", exc_info=True)
            return ApiResponse(code=1002, detail=_("AI connection test failed, please try again later"))
        # 回显模型原文可能被拒答/闲聊污染：结论固定可读文案（原始回复仅用于证明连通）
        return ApiResponse(detail=_("AI provider OK"))
