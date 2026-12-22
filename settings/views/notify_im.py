#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""企业 IM 通知渠道设置视图：retrieve 回显 / partialUpdate 保存 / create 渠道测试。

``?channel=dingtalk|wecom|feishu`` 是必填的「渠道作用域」参数：retrieve /
search-columns / partialUpdate / create 全链路按它定位字段集合（设置页三个页签
各自只读写自己的字段，非密文字段此时必填）；缺失或未知渠道一律 400。

``POST`` 即「测试」：对目标**已启用且凭据齐全**的渠道实际获取一次 token（按表单当前
值，未带字段回退已存配置；token 缓存按凭据摘要隔离，改密不会沿用旧 token）。未启用
渠道标记 Disabled，按失败（1002）反馈渠道未启用。detail 始终可直接展示：失败原因 /
渠道未启用 / 测试完成。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request

from common.contracts import DingTalkClient, FeishuClient, ImSdkError, WeComClient
from common.core.package.availability import is_package_enabled
from common.core.response import ApiResponse
from common.utils import get_logger
from settings.serializers.notify_im import (
    DingTalkSettingSerializer,
    FeiShuSettingSerializer,
    WeComSettingSerializer,
)
from settings.utils.test_connection import build_test_values
from settings.views.settings import BaseSettingViewSet

logger = get_logger(__name__)

_SETTINGS_KEYS = [
    "DINGTALK_ENABLED",
    "DINGTALK_APP_KEY",
    "DINGTALK_APP_SECRET",
    "DINGTALK_AGENT_ID",
    "WECOM_ENABLED",
    "WECOM_CORP_ID",
    "WECOM_CORP_SECRET",
    "WECOM_AGENT_ID",
    "FEISHU_ENABLED",
    "FEISHU_APP_ID",
    "FEISHU_APP_SECRET",
]

_SECRET_KEYS = {"DINGTALK_APP_SECRET", "WECOM_CORP_SECRET", "FEISHU_APP_SECRET"}

# 渠道作用域（?channel=）→ 结果名 / 客户端 / 序列化器 / 可达性字段 / 客户端凭据映射
_CHANNELS = {
    "dingtalk": {
        "name": "DingTalk",
        "client": DingTalkClient,
        "serializer": DingTalkSettingSerializer,
        "required": ("DINGTALK_ENABLED", "DINGTALK_APP_KEY", "DINGTALK_APP_SECRET", "DINGTALK_AGENT_ID"),
        "credentials": {
            "app_key": "DINGTALK_APP_KEY",
            "app_secret": "DINGTALK_APP_SECRET",
            "agent_id": "DINGTALK_AGENT_ID",
        },
    },
    "wecom": {
        "name": "WeCom",
        "client": WeComClient,
        "serializer": WeComSettingSerializer,
        "required": ("WECOM_ENABLED", "WECOM_CORP_ID", "WECOM_CORP_SECRET", "WECOM_AGENT_ID"),
        "credentials": {
            "corp_id": "WECOM_CORP_ID",
            "corp_secret": "WECOM_CORP_SECRET",
            "agent_id": "WECOM_AGENT_ID",
        },
    },
    "feishu": {
        "name": "FeiShu",
        "client": FeishuClient,
        "serializer": FeiShuSettingSerializer,
        "required": ("FEISHU_ENABLED", "FEISHU_APP_ID", "FEISHU_APP_SECRET"),
        "credentials": {"app_id": "FEISHU_APP_ID", "app_secret": "FEISHU_APP_SECRET"},
    },
}


def _im_component_unavailable() -> Any:
    """IM 通知组件（integrations 包）被摘除时的统一业务错误回执。"""
    return ApiResponse(code=1001, detail=_("IM notification service component is not installed"))


def _test_channel(channel: dict[str, Any], values: dict[str, Any]) -> str:
    """单渠道连通性：按生效配置快照（表单值 ∪ 已存配置）测试，不改进程全局。

    返回可直接展示的结果文本（Disabled / 缺配置 / 渠道错误 / OK）。
    """
    if not values.get(channel["required"][0]):
        return str(_("Disabled"))
    missing = [key for key in channel["required"][1:] if not values.get(key)]
    if missing:
        return str(_("Missing configuration: {}").format(", ".join(missing)))
    credentials = {alias: values[key] for alias, key in channel["credentials"].items()}
    try:
        channel["client"](credentials)._cached_token()
    except ImSdkError as exc:
        return str(exc)
    except Exception:  # noqa: BLE001 测试入口兜底，不回显堆栈与底层 URL/凭据
        logger.warning("IM notify test unexpected error for %s", channel["name"], exc_info=True)
        return str(_("Connection test failed"))
    return str(_("OK"))


class ImNotifySettingViewSet(BaseSettingViewSet):
    """企业 IM 通知渠道设置与连通性测试"""

    category = "notify_im"

    def _channel_scope(self) -> str:
        channel = str(self.request.query_params.get("channel") or "")
        if channel not in _CHANNELS:
            raise ValidationError({"channel": _("Unknown channel: {}").format(channel or "-")})
        return channel

    def get_serializer_class(self) -> Any:
        """按必填 `?channel=` 收敛到渠道序列化器（各页签只读写/校验自己的字段）。"""
        return _CHANNELS[self._channel_scope()]["serializer"]

    def metadata_extra_cache_key(self, request: Request) -> str:
        """元数据字段面随 `?channel=` 变化（get_serializer_class 收敛），并入缓存键。"""
        return str(self.request.query_params.get("channel") or "")

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """IM 组件被摘除时返回业务错误。

        避免设置页读取到不可用渠道的字段面。
        """
        if not is_package_enabled("integrations"):
            return _im_component_unavailable()
        return super().retrieve(request, *args, **kwargs)

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """IM 组件被摘除时拒绝写入渠道配置。"""
        if not is_package_enabled("integrations"):
            return _im_component_unavailable()
        return super().update(request, *args, **kwargs)

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """测试{cls}"""
        if not is_package_enabled("integrations"):
            return _im_component_unavailable()
        serializer = self.get_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        scope = self._channel_scope()
        channels = {scope: _CHANNELS[scope]}

        # 测试连接统一口径：按表单值构造生效配置快照传参（未提交键
        # 回退已存配置、write_only 密文留空沿用已存值），不临时 setattr(settings,
        # ...)——并发期间真实请求不可能读到测试值
        values = build_test_values(data, request.data, keys=_SETTINGS_KEYS, secret_keys=_SECRET_KEYS)
        results = {channel["name"]: _test_channel(channel, values) for channel in channels.values()}

        ok, disabled = str(_("OK")), str(_("Disabled"))
        failed = [name for name, result in results.items() if result not in (ok, disabled)]
        if failed:
            return ApiResponse(code=1002, detail=results[failed[0]], data=results)
        if ok not in results.values():
            return ApiResponse(code=1002, detail=_("Channel not enabled"), data=results)
        return ApiResponse(code=1000, detail=_("Test completed"), data=results)
