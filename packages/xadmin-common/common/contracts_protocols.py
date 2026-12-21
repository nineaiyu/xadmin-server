#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``common.contracts`` 白名单契约的类型面（Protocol / Callable / 类型别名）。

每个 ``_CONTRACT_PROVIDERS`` 契约名映射到 :data:`CONTRACT_PROTOCOLS` 的一项：
函数型契约给 ``__call__`` Protocol（签名取实际调用面），模型 / 客户端给消费面 Protocol，
异常类与常量给类型别名。仅描述 ``common`` 侧消费到的最小面，不复制业务实现。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Iterator, Mapping
from typing import Any, Protocol

from .contracts import MenuContract, SystemConfigContract


class _ModelClassContract(Protocol):
    """Django 模型类契约的公共面：管理器 ``objects``。"""

    objects: Any


class UserInfoContract(_ModelClassContract, Protocol):
    """UserInfo 模型类契约（identity.models.User）：common 经 objects 查询并读 pk/username/is_active。"""

    pk: Any
    username: Any
    is_active: Any


class DeptInfoContract(_ModelClassContract, Protocol):
    """DeptInfo 模型类契约（identity.models.Dept）：数据权限主体，读 pk/name。"""

    pk: Any
    name: Any


class UserRoleContract(_ModelClassContract, Protocol):
    """UserRole 模型类契约（identity.models.Role）：角色绑定与种子关联，读 pk/name/menu。"""

    pk: Any
    name: Any
    menu: Any


class PersonalAccessTokenContract(_ModelClassContract, Protocol):
    """PersonalAccessToken 模型类契约（identity.models.PersonalAccessToken）：审计类型判定。"""


class UserPersonalConfigContract(_ModelClassContract, Protocol):
    """UserPersonalConfig 模型类契约（system.models.UserConfig）：用户个人配置缓存基座。"""

    user: Any
    key: Any
    value: Any


class OperationLogContract(_ModelClassContract, Protocol):
    """OperationLog 模型类契约（audit.models.OperationLog）：操作日志写入与查询。"""


class FieldPermissionContract(_ModelClassContract, Protocol):
    """FieldPermission 模型类契约（system.models.FieldPermission）：字段权限树。"""


class DataPermissionContract(_ModelClassContract, Protocol):
    """DataPermission 模型类契约（system.models.DataPermission）：行级权限规则。"""


class ModelLabelFieldContract(_ModelClassContract, Protocol):
    """ModelLabelField 模型类契约（system.models.ModelLabelField）：含 KeyChoices 常量面。"""

    KeyChoices: Any


class ModeTypeAbstractContract(Protocol):
    """数据权限模式常量契约（system.models.ModeTypeAbstract）：ModeChoices.AND/OR。"""

    ModeChoices: Any


class MonitorContract(_ModelClassContract, Protocol):
    """Monitor 模型类契约（ops_monitor.models.Monitor）：心跳采集与 logout 清理。"""


class MonitorAlertContract(_ModelClassContract, Protocol):
    """MonitorAlert 模型类契约（ops_monitor.models.MonitorAlert）：含 Status.FIRING/RESOLVED。"""

    Status: Any


class MonitorSerializerContract(Protocol):
    """MonitorSerializer 契约（ops_monitor.serializers.MonitorSerializer）：心跳数据校验。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def is_valid(self, *, raise_exception: bool = ...) -> bool: ...

    validated_data: Any
    errors: Any


class SystemMessageContract(_ModelClassContract, Protocol):
    """SystemMessage 模型类契约（notifications.models.SystemMessage）：子类化 + objects 查询。"""


class SystemMsgSubscriptionContract(_ModelClassContract, Protocol):
    """SystemMsgSubscription 模型类契约（notifications.models.SystemMsgSubscription）：订阅配置。"""

    message_type: Any
    receive_backends: Any


class UserMessageContract(_ModelClassContract, Protocol):
    """UserMessage 模型类契约（notifications.models.UserMessage）：站内信模型。"""


class SettingContract(_ModelClassContract, Protocol):
    """Setting 模型契约（settings.models.Setting）：加密位与名称刷新。"""

    @classmethod
    def refresh_names(cls, names: Any) -> None: ...


class BACKENDContract(Protocol):
    """消息渠道枚举（notifications.services.BACKEND）：按渠道名访问常量（EMAIL / SMS 等）。"""

    def __getattr__(self, name: str) -> Any: ...


class LoginBlockUtilContract(Protocol):
    """登录账号锁定工具契约（settings.utils.security.LoginBlockUtil）。"""

    def __init__(self, username: str) -> None: ...

    def block(self) -> None: ...

    def is_block(self) -> bool: ...

    @classmethod
    def unblock_user(cls, username: str) -> None: ...

    @classmethod
    def is_user_block(cls, username: str) -> bool: ...


class LoginIpBlockUtilContract(Protocol):
    """登录 IP 锁定工具契约（settings.utils.security.LoginIpBlockUtil）。"""

    def __init__(self, ip: str) -> None: ...

    def set_block_if_need(self) -> None: ...

    def clean_block_if_need(self) -> None: ...

    def is_block(self) -> bool: ...

    def get_block_info(self) -> Any: ...


class EmitWebhookEventContract(Protocol):
    """Webhook 事件投递（open_platform.webhook.delivery.emit_webhook_event）。"""

    def __call__(self, event: str, data: dict[str, Any]) -> int: ...


class GetActiveSuperuserQuerysetContract(Protocol):
    """在用超管 queryset（identity.services.get_active_superuser_queryset）。"""

    def __call__(self) -> Any: ...


class PublishApiQuotaWarningContract(Protocol):
    """API 配额告警（open_platform.contracts.publish_api_quota_warning）。"""

    def __call__(self, info: Any) -> None: ...


class MaybeAlertSensitiveOperationContract(Protocol):
    """敏感操作告警分流（audit.notifications_alert.maybe_alert_sensitive_operation）。"""

    def __call__(self, info: dict[str, Any]) -> None: ...


class ApplyGrantFieldsContract(Protocol):
    """应用凭证字段授权（open_platform.contracts.apply_grant_fields）。"""

    def __call__(self, request: Any, model_label: Any, allowed: Any) -> Any: ...


class ApplyGrantRowScopeContract(Protocol):
    """应用凭证行级授权（open_platform.contracts.apply_grant_row_scope）。"""

    def __call__(self, request: Any, queryset: Any) -> Any: ...


class ApplicationOfRequestContract(Protocol):
    """请求关联的应用凭证解析（identity.services.application_of_request）。"""

    def __call__(self, request: Any) -> Any: ...


class EnforceApplicationGrantContract(Protocol):
    """应用凭证权限点校验（identity.services.enforce_application_grant）。"""

    def __call__(self, request: Any, view: Any) -> Any: ...


class ResolveRequestMenuPkContract(Protocol):
    """按请求路径解析应用凭证菜单（identity.services.resolve_request_menu_pk）。"""

    def __call__(self, request: Any) -> Any: ...


class ApplyMaskContract(Protocol):
    """字段掩码单值脱敏（audit.utils.mask.apply_mask）。"""

    def __call__(self, value: Any, rule: dict[str, Any]) -> Any: ...


class GetMaskRulesContract(Protocol):
    """字段掩码规则加载（datamask.mask_rules.get_mask_rules）。"""

    def __call__(self, model_label: str) -> list[dict[str, Any]]: ...


class RecordOriginalChannelAccessContract(Protocol):
    """原文通道访问审计（audit.utils.mask.record_original_channel_access）。"""

    def __call__(self, request: Any, user: Any, model_label: str | None = None) -> None: ...


class EnsureImpactConfirmedContract(Protocol):
    """删除影响面确认校验（audit.utils.impact.ensure_impact_confirmed）。"""

    def __call__(self, view: Any, request: Any, instances: Any = None, queryset: Any = None) -> None: ...


class ImpactForManyContract(Protocol):
    """批量影响面预览（audit.utils.impact.impact_for_many）。"""

    def __call__(self, objects: Iterable[Any]) -> dict[str, Any]: ...


class GuardedModelsContract(Protocol):
    """影响面保护模型清单（audit.utils.impact.guarded_models）。"""

    def __call__(self) -> set[str]: ...


class SyncModelFieldContract(Protocol):
    """模型字段权限树同步（system.services.sync_model_field）。"""

    def __call__(self) -> Any: ...


class ScanPermissionGapsContract(Protocol):
    """权限点缺口扫描（system.services.scan_permission_gaps）。"""

    def __call__(self) -> Any: ...


class RegisterMessageContract(Protocol):
    """消息渠道生产者装饰器（notifications.registry.register_message）。"""

    def __call__(self, cls: Any) -> Any: ...


class ProcessApprovalContract(Protocol):
    """审批流拦截入口（approval.services.approval.lifecycle.process_approval）。"""

    def __call__(self, *args: Any, **kwargs: Any) -> Any: ...


class EvaluateLoginPolicyForRequestContract(Protocol):
    """登录访问策略评估（identity.services.auth_login.evaluate_login_policy_for_request）。"""

    def __call__(self, request: Any, user_obj: Any, ipaddr: Any) -> Any: ...


class IsLoginMfaRequiredContract(Protocol):
    """登录 MFA 判定（mfa.services.is_login_mfa_required）。"""

    def __call__(self, user: Any) -> bool: ...


class GetLoginMfaMethodsContract(Protocol):
    """登录 MFA 方式探测（mfa.services.get_login_mfa_methods）。"""

    def __call__(self, user: Any, request: Any = None) -> list[dict[str, Any]]: ...


class RecordFilePurgeAuditContract(Protocol):
    """回收站物理清除审计（file.services.record_file_purge_audit）。"""

    def __call__(self, instance: Any, request: Any = None) -> None: ...


class LoadSmsProviderContract(Protocol):
    """短信供应商加载入口（integrations.sdk.sms.endpoint.load_sms_provider）。"""

    def __call__(self, category: str) -> Any: ...


class ChatCompletionsClientContract(Protocol):
    """AI 对话客户端（integrations.sdk.ai.chat.ChatCompletionsClient）。"""

    def __init__(self, credentials: Any) -> None: ...

    def chat(self, messages: list[Any], **overrides: Any) -> str: ...

    def chat_tools(
        self, messages: list[Any], tools: list[Any], tool_choice: str = ..., **overrides: Any
    ) -> dict[str, Any]: ...

    def chat_stream(self, messages: list[Any], **overrides: Any) -> Iterator[dict[str, Any]]: ...


class AsyncChatCompletionsClientContract(Protocol):
    """AI 异步对话客户端（integrations.sdk.ai.async_chat.AsyncChatCompletionsClient）。"""

    def __init__(self, credentials: Any) -> None: ...

    def chat(self, messages: list[Any], **overrides: Any) -> str: ...

    def chat_tools(
        self, messages: list[Any], tools: list[Any], tool_choice: str = ..., **overrides: Any
    ) -> dict[str, Any]: ...

    def chat_stream(self, messages: list[Any], **overrides: Any) -> AsyncIterator[dict[str, str]]: ...


class EmbeddingClientContract(Protocol):
    """AI 向量化客户端（integrations.sdk.ai.embeddings.EmbeddingClient）。"""

    def __init__(self, credentials: Any) -> None: ...

    def embed(self, texts: list[Any]) -> list[list[float]]: ...


class SMSContract(Protocol):
    """短信发送客户端（integrations.sdk.sms.endpoint.SMS）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def send_sms(
        self,
        phone_numbers: list[str],
        sign_name: str,
        template_code: str,
        template_param: dict[str, Any],
        **kwargs: Any,
    ) -> Any: ...

    def send_verify_code(self, phone_number: str, code: str) -> Any: ...


class DingTalkClientContract(Protocol):
    """钉钉 IM 客户端（integrations.sdk.im.dingtalk.DingTalkClient）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def get_userid_by_unionid(self, union_id: str) -> str: ...

    def send_text(self, accounts: Any, content: Any) -> None: ...


class FeishuClientContract(Protocol):
    """飞书 IM 客户端（integrations.sdk.im.feishu.FeishuClient）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def send_text(self, accounts: Any, content: Any) -> None: ...


class WeComClientContract(Protocol):
    """企业微信 IM 客户端（integrations.sdk.im.wecom.WeComClient）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def send_text(self, accounts: Any, content: Any) -> None: ...


#: 异常类契约：提供方是异常类本身（type[Exception]）
AiSdkErrorContract = type[Exception]
CodeErrorContract = type[Exception]
CodeExpiredContract = type[Exception]
CodeSendOverRateContract = type[Exception]
ImSdkErrorContract = type[Exception]

#: 常量 / 注册表契约
API_ACTION_SPECSContract = Mapping[str, Any]
SMS_BACKENDSContract = type[Any]

#: 契约名 → 类型面（与 common/contracts.py 的 ``_CONTRACT_PROVIDERS`` 一一对应）
CONTRACT_PROTOCOLS: dict[str, Any] = {
    "UserInfo": UserInfoContract,
    "DeptInfo": DeptInfoContract,
    "UserRole": UserRoleContract,
    "PersonalAccessToken": PersonalAccessTokenContract,
    "SystemConfig": SystemConfigContract,
    "UserPersonalConfig": UserPersonalConfigContract,
    "OperationLog": OperationLogContract,
    "Menu": MenuContract,
    "FieldPermission": FieldPermissionContract,
    "DataPermission": DataPermissionContract,
    "ModelLabelField": ModelLabelFieldContract,
    "ModeTypeAbstract": ModeTypeAbstractContract,
    "Monitor": MonitorContract,
    "MonitorAlert": MonitorAlertContract,
    "MonitorSerializer": MonitorSerializerContract,
    "emit_webhook_event": EmitWebhookEventContract,
    "get_active_superuser_queryset": GetActiveSuperuserQuerysetContract,
    "publish_api_quota_warning": PublishApiQuotaWarningContract,
    "maybe_alert_sensitive_operation": MaybeAlertSensitiveOperationContract,
    "apply_grant_fields": ApplyGrantFieldsContract,
    "apply_grant_row_scope": ApplyGrantRowScopeContract,
    "application_of_request": ApplicationOfRequestContract,
    "enforce_application_grant": EnforceApplicationGrantContract,
    "resolve_request_menu_pk": ResolveRequestMenuPkContract,
    "apply_mask": ApplyMaskContract,
    "get_mask_rules": GetMaskRulesContract,
    "record_original_channel_access": RecordOriginalChannelAccessContract,
    "ensure_impact_confirmed": EnsureImpactConfirmedContract,
    "impact_for_many": ImpactForManyContract,
    "guarded_models": GuardedModelsContract,
    "sync_model_field": SyncModelFieldContract,
    "scan_permission_gaps": ScanPermissionGapsContract,
    "BACKEND": BACKENDContract,
    "SystemMessage": SystemMessageContract,
    "SystemMsgSubscription": SystemMsgSubscriptionContract,
    "UserMessage": UserMessageContract,
    "register_message": RegisterMessageContract,
    "process_approval": ProcessApprovalContract,
    "API_ACTION_SPECS": API_ACTION_SPECSContract,
    "Setting": SettingContract,
    "LoginBlockUtil": LoginBlockUtilContract,
    "LoginIpBlockUtil": LoginIpBlockUtilContract,
    "evaluate_login_policy_for_request": EvaluateLoginPolicyForRequestContract,
    "is_login_mfa_required": IsLoginMfaRequiredContract,
    "get_login_mfa_methods": GetLoginMfaMethodsContract,
    "record_file_purge_audit": RecordFilePurgeAuditContract,
    "AiSdkError": AiSdkErrorContract,
    "ChatCompletionsClient": ChatCompletionsClientContract,
    "AsyncChatCompletionsClient": AsyncChatCompletionsClientContract,
    "EmbeddingClient": EmbeddingClientContract,
    "CodeError": CodeErrorContract,
    "CodeExpired": CodeExpiredContract,
    "CodeSendOverRate": CodeSendOverRateContract,
    "SMS": SMSContract,
    "SMS_BACKENDS": SMS_BACKENDSContract,
    "load_sms_provider": LoadSmsProviderContract,
    "ImSdkError": ImSdkErrorContract,
    "DingTalkClient": DingTalkClientContract,
    "FeishuClient": FeishuClientContract,
    "WeComClient": WeComClientContract,
}
