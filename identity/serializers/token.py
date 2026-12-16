#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""个人访问令牌（PAT）序列化器。

明文 token 仅在创建时返回一次（get_token 读取实例上的临时属性，不落库）；
其余字段照常。属主由 pre_save 信号写入 creator，禁止客户端指定。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.core.auth import normalize_scope_entry
from common.core.serializers import BaseModelSerializer
from identity.models.token import ApiApplication, ApiApplicationGrant, PersonalAccessToken
from identity.services.token_issue import new_token_secret
from identity.utils.ip_allowlist import clean_ip_allowlist

#: 单条 scope 的最大长度：scope 按请求逐条执行 ``re.search``，长度上限用于收敛
#: 灾难性回溯（ReDoS）面——正常路径前缀/正则远小于该值
MAX_SCOPE_ENTRY_LENGTH = 256
#: scope 条目数上限：与「接口范围勾选」的菜单量级匹配，超限说明是脚本误用
MAX_SCOPE_ENTRIES = 200


def _clean_scope_entries(value: Any) -> Any:
    """scope 清单写入口径（PAT 与开放平台应用共用，应用 scope 会下发为 OAuth 访问凭证）。

    - 非清单/含非字符串项 → 400；
    - 去空白、丢弃空串、去重；
    - 逐条经 :func:`normalize_scope_entry` 锚定（手写 `api/identity/user` 不再粘连
      命中 `/api/identity/user-logs`），正则非法直接拒绝而非静默跳过；
    - 单条长度与条目数设上限（逐请求执行的正则属于攻击面，收敛 ReDoS 与刷量）。
    """
    if value in (None, ""):
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise serializers.ValidationError(_("Scopes must be a list of path strings"))
    if len(value) > MAX_SCOPE_ENTRIES:
        raise serializers.ValidationError(
            _("Too many scope entries: at most %(max)s allowed") % {"max": MAX_SCOPE_ENTRIES}
        )
    cleaned = []
    for item in value:
        text = item.strip()
        if not text:
            continue
        if len(text) > MAX_SCOPE_ENTRY_LENGTH:
            raise serializers.ValidationError(
                _("Scope entry is too long: at most %(max)s characters") % {"max": MAX_SCOPE_ENTRY_LENGTH}
            )
        try:
            entry = normalize_scope_entry(text)
        except ValueError as exc:
            raise serializers.ValidationError(_("Invalid scope pattern: %(entry)s") % {"entry": text}) from exc
        if entry and entry not in cleaned:
            cleaned.append(entry)
    return cleaned


class PersonalAccessTokenSerializer(BaseModelSerializer):
    # 明文令牌：仅创建响应携带一次，列表/详情恒为 None
    token = serializers.SerializerMethodField(label=_("Token"))
    token_prefix = serializers.CharField(label=_("Token prefix"), read_only=True)
    last_used_time = serializers.DateTimeField(label=_("Last used time"), read_only=True)
    # scope 清单：允许的路径前缀/正则（可带方法前缀）。空清单 = 不限范围，但创建/更新
    # 时必须显式传 unrestricted=true 确认（避免默认路径静默签发全量面凭证）；
    # 既有空 scope 存量凭证运行期语义不变（空=不限，见 path_allowed_by_scopes）
    scopes = serializers.JSONField(
        label=_("Scopes"),
        required=False,
        allow_null=True,
        help_text=_("List of allowed path prefixes or regexes; empty requires unrestricted confirmation"),
    )
    # 「不限范围」确认位：write-only、不落库，仅本次创建/更新请求内生效
    unrestricted = serializers.BooleanField(
        label=_("Unrestricted access"),
        required=False,
        write_only=True,
        help_text=_("Confirm to allow this token to access all APIs permitted by its owner"),
    )
    # IP 白名单：单个 IP 或 CIDR 网段（空 = 不限来源 IP），update 允许改写
    ip_allowlist = serializers.JSONField(
        label=_("Ip allowlist"),
        required=False,
        allow_null=True,
        help_text=_("Allowed source IPs or CIDR networks; empty means unrestricted"),
    )

    class Meta:
        model = PersonalAccessToken
        fields = [
            "pk",
            "name",
            "token",
            "token_prefix",
            "scopes",
            "unrestricted",
            "ip_allowlist",
            "description",
            "is_active",
            "expired_at",
            "last_used_time",
            "created_time",
            "updated_time",
        ]
        table_fields = [
            "pk",
            "name",
            "token_prefix",
            "scopes",
            "ip_allowlist",
            "is_active",
            "expired_at",
            "last_used_time",
            "description",
            "created_time",
        ]
        extra_kwargs = {
            "name": {"required": True, "allow_blank": False, "max_length": 128},
            "description": {"required": False, "allow_blank": True},
            "expired_at": {"required": False, "allow_null": True},
        }

    def get_token(self, obj: Any) -> Any:
        return getattr(obj, "_plain_token", None)

    def validate_scopes(self, value: Any) -> Any:
        """scope 清单清洗：字符串清单、去空白、去重、**逐条锚定**；None/空 = 不限。

        手写条目（如 ``api/identity/user``）在保存时规范为锚定形态
        ``^(?:/api/identity/user)(/.*)?$``：放行该地址及其子路径，但不再粘性命中
        ``/api/identity/user-logs``；``^…$`` 形态（权限点勾选生成的条目）原样保留。
        空清单的「不限」语义在对象级 validate 里要求显式 ``unrestricted`` 确认。
        """
        return _clean_scope_entries(value)

    def validate_ip_allowlist(self, value: Any) -> Any:
        """IP 白名单清洗：去空白、去重、逐条校验 IP/CIDR 格式；None/空 = 不限。"""
        return clean_ip_allowlist(value)

    def validate(self, attrs: Any) -> Any:
        """空 scope 必须显式确认「不限」：默认路径不再静默签发全量面凭证。

        - 创建：最终 scopes 为空（未传 / None / 空清单）且未传
          ``unrestricted=true`` → 400（字段错误挂在 scopes 上）；
        - 更新：仅当本次请求**显式改写** scopes 时才校验（把范围清空同样需要确认）；
          只改名称 / 吊销 / 续期的更新不回溯——存量空 scope 凭证不受影响，
          运行期「空=不限」的解析语义保持不变（见 path_allowed_by_scopes）。
        """
        unrestricted = bool(attrs.pop("unrestricted", False))
        if self.instance is not None and "scopes" not in attrs:
            return attrs
        # 字段级清洗后 scopes 恒为清单（None/空串归一为 []），空清单 = 不限范围
        if not attrs.get("scopes") and not unrestricted:
            raise serializers.ValidationError(
                {"scopes": _("Scopes cannot be empty unless unrestricted access is explicitly confirmed")}
            )
        return attrs

    def create(self, validated_data: Any) -> Any:
        # 明文仅此一次：pat_ 前缀 + 32 字节 URL 安全随机串（签发口径经 token service）
        raw_token, token_hash, token_prefix = new_token_secret()
        validated_data["token_hash"] = token_hash
        validated_data["token_prefix"] = token_prefix
        instance = super().create(validated_data)
        instance._plain_token = raw_token
        return instance

    def update(self, instance: Any, validated_data: Any) -> Any:
        # 凭证本体不可变：吊销走 is_active，续期走 expired_at，哈希/前缀禁止改写
        validated_data.pop("token_hash", None)
        validated_data.pop("token_prefix", None)
        return super().update(instance, validated_data)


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
        from task.contracts import validate_url

        if not isinstance(value, list):
            raise serializers.ValidationError(_("Callback urls must be a list"))
        return [validate_url(url) for url in value]

    def validate_scopes(self, value: Any) -> Any:
        """应用 scope 与 PAT 同口径锚定（应用 scope 会作为 OAuth 访问凭证下发）。"""
        return _clean_scope_entries(value)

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
        from identity.utils.api_grant import validate_grant_payload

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
