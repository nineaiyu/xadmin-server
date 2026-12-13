#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""外部 MCP 服务器序列化器：连接配置 CRUD（令牌明文只进不出）。

- ``url`` 写入侧过出站守卫（https 强制 / http 仅 loopback 或白名单）；
- ``auth_token`` 明文进 → signer 加密落库；回显只给 ``auth_token_set`` 布尔；
- ``allowed_tools`` 为调用白名单（空 = 全部禁止，fail-closed），写入侧去重收敛；
- ``expose_to_ai`` 控制白名单内工具是否进 AI 动作目录（默认 False，fail-closed）。
"""

import re
from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from ai.models.mcp import McpServer
from ai.services.mcp.mcp_client import tools_with_callable, validate_server_url
from common.base.crypto import signer
from common.core.fields import DisplayRelatedField
from common.core.response.validation import trim_required
from common.core.serializers import BaseModelSerializer
from common.utils.outbound import OutboundBlocked

MAX_ALLOWED_TOOLS = 100
MAX_TOOL_NAME_LENGTH = 128
#: HTTP 头名（RFC 7230 token）
HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")


def _encrypt_token(value: str) -> str:
    value = (value or "").strip()
    return signer.encrypt(value.encode("utf-8")).decode("utf-8") if value else ""


class McpServerSerializer(BaseModelSerializer):
    """外部 MCP 服务器：auth_token 明文进 → 加密存；回显只给 auth_token_set 布尔。"""

    creator = DisplayRelatedField(
        read_only=True, allow_null=True, label=_("Creator"), label_builder=lambda v: v.username
    )
    auth_token = serializers.CharField(
        required=False, allow_blank=True, write_only=True, max_length=512, label=_("Auth token")
    )
    auth_token_set = serializers.SerializerMethodField(label=_("Auth token set"))
    # 工具快照在序列化时逐条补 callable 标记（与 call 端点准入规则同口径），
    # 后端规则变更后列表标记即时生效；原始快照不入此逻辑（read_only 展示面）
    tools_snapshot = serializers.SerializerMethodField(label=_("Tools snapshot"))
    tools_count = serializers.SerializerMethodField(label=_("Tools count"))

    class Meta:
        model = McpServer
        fields = [
            "pk",
            "name",
            "url",
            "auth_header",
            "auth_token",
            "auth_token_set",
            "timeout",
            "allowed_tools",
            "enabled",
            "expose_to_ai",
            "daily_call_limit",
            "tools_snapshot",
            "tools_count",
            "last_synced_time",
            "last_sync_error",
            "remark",
            "creator",
            "created_time",
            "updated_time",
        ]
        # pk 由服务端生成：落进 read_only 才不会被元数据表单渲染成可编辑的「ID」输入框
        read_only_fields = [
            "pk",
            "auth_token_set",
            "tools_snapshot",
            "tools_count",
            "last_synced_time",
            "last_sync_error",
        ]
        table_fields = [
            "name",
            "url",
            "enabled",
            "expose_to_ai",
            "tools_count",
            "last_synced_time",
            "last_sync_error",
            "remark",
            "updated_time",
        ]

    def get_auth_token_set(self, obj: Any) -> bool:
        return bool(obj.auth_token)

    def get_tools_snapshot(self, obj: Any) -> list[Any]:
        return tools_with_callable(obj, obj.tools_snapshot or [])

    def get_tools_count(self, obj: Any) -> int:
        return len(obj.tools_snapshot or [])

    def validate_name(self, value: Any) -> Any:
        return trim_required(value, _("Server name is required"))

    def validate_url(self, value: Any) -> Any:
        try:
            return validate_server_url(value)
        except (OutboundBlocked, ValueError) as exc:  # 出站守卫拒绝 / 畸形 URL → DRF 字段错误
            raise serializers.ValidationError(_error_messages(exc)) from exc

    def validate_timeout(self, value: Any) -> Any:
        if value is None:
            return 30
        try:
            timeout = int(value)
        except (TypeError, ValueError):
            raise serializers.ValidationError(_("Timeout must be an integer between 5 and 120 seconds")) from None
        if not 5 <= timeout <= 120:
            raise serializers.ValidationError(_("Timeout must be between 5 and 120 seconds"))
        return timeout

    def validate_daily_call_limit(self, value: Any) -> Any:
        # 0 = 不限（缺省）；配额是治理护栏不是限流器，上限给到宽裕的六位数
        try:
            limit = int(value or 0)
        except (TypeError, ValueError):
            raise serializers.ValidationError(_("Daily call limit must be an integer between 0 and 999999")) from None
        if not 0 <= limit <= 999999:
            raise serializers.ValidationError(_("Daily call limit must be between 0 and 999999"))
        return limit

    def validate_auth_header(self, value: Any) -> Any:
        header = (value or "").strip()
        if header and not HEADER_RE.match(header):
            raise serializers.ValidationError(_("Auth header must be a valid HTTP header name"))
        return header

    def validate_allowed_tools(self, value: Any) -> Any:
        if value in (None, ""):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError(_("Allowed tools must be a list"))
        names: list[str] = []
        for item in value:
            name = str(item or "").strip()
            if not name:
                continue
            if len(name) > MAX_TOOL_NAME_LENGTH:
                raise serializers.ValidationError(_("Tool name is too long"))
            if name not in names:
                names.append(name)
        if len(names) > MAX_ALLOWED_TOOLS:
            raise serializers.ValidationError(_("Too many allowed tools (max {})").format(MAX_ALLOWED_TOOLS))
        return names

    def create(self, validated_data: Any) -> Any:
        token = validated_data.pop("auth_token", None)
        if token is not None:
            validated_data["auth_token"] = _encrypt_token(token)
        return super().create(validated_data)

    def update(self, instance: Any, validated_data: Any) -> Any:
        token = validated_data.pop("auth_token", None)
        if token is not None:
            validated_data["auth_token"] = _encrypt_token(token)
        return super().update(instance, validated_data)


def _error_messages(exc: Any) -> list[Any]:
    messages = getattr(exc, "messages", None)
    if messages:
        return [str(item) for item in messages]
    return [str(exc)]
