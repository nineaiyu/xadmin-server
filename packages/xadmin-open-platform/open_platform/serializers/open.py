#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""开放平台应用与其资源授权规则序列化器。

client_id / client_secret_prefix 只读（由服务端生成）；client_secret 与 callback_secret
的明文仅在创建/重置响应中返回一次（视图层注入，不经本序列化器）。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.core.serializers import BaseModelSerializer
from identity.contracts import (
    ApiApplication,
    ApiApplicationGrant,
    clean_ip_allowlist,
    clean_scope_entries,
    validate_grant_payload,
)
from task.contracts import validate_url


class ApiApplicationSerializer(BaseModelSerializer):
    """开放平台应用序列化器。

    client_id / client_secret_prefix 只读（由服务端生成）；client_secret 与 callback_secret
    的明文仅在创建/重置响应中返回一次（视图层注入，不经本序列化器）。
    """

    class Meta:
        model = ApiApplication
        fields = [
            "pk",
            "name",
            "client_id",
            "client_secret_prefix",
            "scopes",
            "ip_allowlist",
            "rate_limit_per_minute",
            "callback_urls",
            "token_ttl_seconds",
            "daily_quota",
            "quota_alert_percent",
            "daily_quota_hard",
            "is_active",
            "expired_at",
            "description",
            "created_time",
            "updated_time",
        ]
        read_only_fields = ["client_id", "client_secret_prefix"]
        table_fields = [
            "name",
            "client_id",
            "scopes",
            "rate_limit_per_minute",
            "daily_quota",
            "is_active",
            "created_time",
        ]

    def validate_callback_urls(self, value: Any) -> Any:
        """回调地址写入校验：https 强制（loopback http 例外），复用 webhook 同口径。"""
        if not isinstance(value, list):
            raise serializers.ValidationError(_("Callback urls must be a list"))
        return [validate_url(url) for url in value]

    def validate_scopes(self, value: Any) -> Any:
        """应用 scope 与 PAT 同口径锚定（应用 scope 会作为 OAuth 访问凭证下发）。"""
        return clean_scope_entries(value)

    def validate_ip_allowlist(self, value: Any) -> Any:
        return clean_ip_allowlist(value)

    def validate_rate_limit_per_minute(self, value: Any) -> Any:
        if value is not None and value < 0:
            raise serializers.ValidationError(_("Rate limit cannot be negative"))
        return value

    def validate_daily_quota(self, value: Any) -> Any:
        if value is not None and value < 0:
            raise serializers.ValidationError(_("Daily quota cannot be negative"))
        return value

    def validate_quota_alert_percent(self, value: Any) -> Any:
        if value is not None and not 1 <= value <= 100:
            raise serializers.ValidationError(_("Quota alert percent must be between 1 and 100"))
        return value


class ApiApplicationGrantSerializer(BaseModelSerializer):
    """应用资源授权规则（四级授权）。

    ``model × actions × fields × row_filter`` 四级结构；写入校验与运行时判定同口径
    （模型/动作/字段必须真实存在，行级规则复用数据权限规则编译器校验）。
    """

    class Meta:
        model = ApiApplicationGrant
        fields = [
            "pk",
            "model",
            "actions",
            "fields",
            "row_filter",
            "is_active",
            "description",
            "created_time",
        ]
        read_only_fields = ["created_time"]
        table_fields = ["model", "actions", "fields", "is_active", "created_time"]

    def validate(self, attrs: Any) -> Any:
        instance = self.instance
        model_label = attrs.get("model", getattr(instance, "model", None))
        actions = attrs.get("actions", getattr(instance, "actions", None))
        fields = attrs.get("fields", getattr(instance, "fields", None))
        row_filter = attrs.get("row_filter", getattr(instance, "row_filter", None))
        # 校验面与展示面同源：非超管只能保存本人可授权的模型/动作/字段
        user = getattr(self.context.get("request"), "user", None)
        actions, fields, row_filter = validate_grant_payload(model_label, actions, fields, row_filter, user=user)
        attrs["actions"] = actions
        attrs["fields"] = fields
        attrs["row_filter"] = row_filter
        return attrs
