#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""AI 平台对外契约门面（``ai.contracts``）。

框架层（common）经此消费 AI 能力：跨 app 门禁规定 common 只允许
``from <app>.contracts import ...`` 模块级引用业务 app。``ai.services`` 仅保留
兼容转发，业务服务模块后续落在 ``ai/services/`` 下。

动作注册表由各应用 ``ai_declarations.py`` 声明、``ai.services.actions.ai_registry`` 自动
发现合并；本门面只负责把合并结果交给框架层（OpenAPI 元数据派生等消费面），
不持有第二份能力清单。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "ActionSpec",  # noqa: F822
    "IN_QUERY",  # noqa: F822
    "MAX_CATALOG_FORMS",  # noqa: F822
    "MAX_REASON_LENGTH",  # noqa: F822
    "PATH_PLACEHOLDER",  # noqa: F822
    "StreamMasker",  # noqa: F822
    "action_specs",  # noqa: F822
    "ai_action_enabled",  # noqa: F822
    "ai_context_limit",  # noqa: F822
    "ai_credentials",  # noqa: F822
    "ai_persona",  # noqa: F822
    "always_available",  # noqa: F822
    "annotate_reference",  # noqa: F822
    "api_action",  # noqa: F822
    "api_action_specs",
    "ask",  # noqa: F822
    "backfill_legacy_conversations",  # noqa: F822
    "build_action_url",  # noqa: F822
    "build_draft_prompt",  # noqa: F822
    "clip_reasoning",  # noqa: F822
    "draft_summary",  # noqa: F822
    "is_configured",  # noqa: F822
    "is_enabled",  # noqa: F822
    "mask_text",  # noqa: F822
    "native_draft_result",  # noqa: F822
    "native_tools_enabled",  # noqa: F822
    "never_requires_approval",  # noqa: F822
    "parse_draft",  # noqa: F822
    "persist_message",  # noqa: F822
    "quota_error",  # noqa: F822
    "remove_chunks",  # noqa: F822
    "requires_approval_high_risk",  # noqa: F822
    "structured_chat_client",  # noqa: F822
    "tracked_chat",  # noqa: F822
    "tracked_chat_stream",  # noqa: F822
    "upsert_upload_document",  # noqa: F822
    "user_can_visit",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块（AI 服务动作 / 助手 / 用量 / 配置子域）
_LAZY_EXPORTS = {
    "ActionSpec": "ai.services.actions.ai_action_types",
    "MAX_CATALOG_FORMS": "ai.services.actions.ai_action_types",
    "MAX_REASON_LENGTH": "ai.services.actions.ai_action_types",
    "always_available": "ai.services.actions.ai_action_types",
    "never_requires_approval": "ai.services.actions.ai_action_types",
    "IN_QUERY": "ai.services.actions.ai_api_actions",
    "api_action": "ai.services.actions.ai_api_actions",
    "requires_approval_high_risk": "ai.services.actions.ai_api_actions",
    "PATH_PLACEHOLDER": "ai.services.actions.ai_api_params",
    "build_action_url": "ai.services.actions.ai_api_params",
    "action_specs": "ai.services.actions.ai_registry",
    "ai_action_enabled": "ai.services.actions.ai_actions",
    "build_draft_prompt": "ai.services.actions.ai_actions",
    "draft_summary": "ai.services.actions.ai_actions",
    "native_draft_result": "ai.services.actions.ai_actions",
    "parse_draft": "ai.services.actions.ai_actions",
    "user_can_visit": "ai.services.actions.ai_actions",
    "StreamMasker": "ai.services.assistant.ai_guard",
    "annotate_reference": "ai.services.assistant.ai_guard",
    "mask_text": "ai.services.assistant.ai_guard",
    "ai_context_limit": "ai.services.assistant.ai",
    "ai_credentials": "ai.services.assistant.ai",
    "ai_persona": "ai.services.assistant.ai",
    "ask": "ai.services.assistant.ai",
    "is_enabled": "ai.services.assistant.ai",
    "native_tools_enabled": "ai.services.assistant.ai",
    "remove_chunks": "ai.services.assistant.ai",
    "upsert_upload_document": "ai.services.assistant.ai",
    "backfill_legacy_conversations": "ai.services.assistant.ai_chat",
    "clip_reasoning": "ai.services.assistant.ai_chat",
    "persist_message": "ai.services.assistant.ai_chat",
    "is_configured": "ai.services.assistant.ai_config",
    "structured_chat_client": "ai.services.assistant.ai_config",
    "quota_error": "ai.services.assistant.ai_usage",
    "tracked_chat": "ai.services.assistant.ai_usage",
    "tracked_chat_stream": "ai.services.assistant.ai_usage",
}


def api_action_specs() -> dict[str, Any]:
    """AI 动作声明注册表（MCP / 助手页 / function calling / OpenAPI 元数据同源）。"""
    from ai.services.actions.ai_registry import action_specs

    return action_specs()


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from ai.services.actions.ai_action_types import MAX_CATALOG_FORMS as MAX_CATALOG_FORMS  # noqa: F401
    from ai.services.actions.ai_action_types import MAX_REASON_LENGTH as MAX_REASON_LENGTH  # noqa: F401
    from ai.services.actions.ai_action_types import ActionSpec as ActionSpec  # noqa: F401
    from ai.services.actions.ai_action_types import always_available as always_available  # noqa: F401
    from ai.services.actions.ai_action_types import never_requires_approval as never_requires_approval  # noqa: F401
    from ai.services.actions.ai_actions import ai_action_enabled as ai_action_enabled  # noqa: F401
    from ai.services.actions.ai_actions import build_draft_prompt as build_draft_prompt  # noqa: F401
    from ai.services.actions.ai_actions import draft_summary as draft_summary  # noqa: F401
    from ai.services.actions.ai_actions import native_draft_result as native_draft_result  # noqa: F401
    from ai.services.actions.ai_actions import parse_draft as parse_draft  # noqa: F401
    from ai.services.actions.ai_actions import user_can_visit as user_can_visit  # noqa: F401
    from ai.services.actions.ai_api_actions import IN_QUERY as IN_QUERY  # noqa: F401
    from ai.services.actions.ai_api_actions import api_action as api_action  # noqa: F401
    from ai.services.actions.ai_api_actions import (
        requires_approval_high_risk as requires_approval_high_risk,  # noqa: F401
    )
    from ai.services.actions.ai_api_params import PATH_PLACEHOLDER as PATH_PLACEHOLDER  # noqa: F401
    from ai.services.actions.ai_api_params import build_action_url as build_action_url  # noqa: F401
    from ai.services.actions.ai_registry import action_specs as action_specs  # noqa: F401
    from ai.services.assistant.ai import ai_context_limit as ai_context_limit  # noqa: F401
    from ai.services.assistant.ai import ai_credentials as ai_credentials  # noqa: F401
    from ai.services.assistant.ai import ai_persona as ai_persona  # noqa: F401
    from ai.services.assistant.ai import ask as ask  # noqa: F401
    from ai.services.assistant.ai import is_enabled as is_enabled  # noqa: F401
    from ai.services.assistant.ai import native_tools_enabled as native_tools_enabled  # noqa: F401
    from ai.services.assistant.ai import remove_chunks as remove_chunks  # noqa: F401
    from ai.services.assistant.ai import upsert_upload_document as upsert_upload_document  # noqa: F401
    from ai.services.assistant.ai_chat import (
        backfill_legacy_conversations as backfill_legacy_conversations,  # noqa: F401
    )
    from ai.services.assistant.ai_chat import clip_reasoning as clip_reasoning  # noqa: F401
    from ai.services.assistant.ai_chat import persist_message as persist_message  # noqa: F401
    from ai.services.assistant.ai_config import is_configured as is_configured  # noqa: F401
    from ai.services.assistant.ai_config import structured_chat_client as structured_chat_client  # noqa: F401
    from ai.services.assistant.ai_guard import StreamMasker as StreamMasker  # noqa: F401
    from ai.services.assistant.ai_guard import annotate_reference as annotate_reference  # noqa: F401
    from ai.services.assistant.ai_guard import mask_text as mask_text  # noqa: F401
    from ai.services.assistant.ai_usage import quota_error as quota_error  # noqa: F401
    from ai.services.assistant.ai_usage import tracked_chat as tracked_chat  # noqa: F401
    from ai.services.assistant.ai_usage import tracked_chat_stream as tracked_chat_stream  # noqa: F401


def __getattr__(name: str) -> Any:
    # 惰性再导出：注册表常量供声明式消费方按需获取（首次访问触发发现）
    if name == "API_ACTION_SPECS":
        return api_action_specs()
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS) | {"API_ACTION_SPECS"})
