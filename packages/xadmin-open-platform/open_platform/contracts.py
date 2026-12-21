#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""开放平台对外契约门面（``open_platform.contracts``）。

跨 app 消费开放平台能力统一经此导入：应用凭据签发与校验、OAuth 协议引擎、
令牌签发与 Webhook 投递/事件目录。实现落在 ``open_platform.services`` 与
``open_platform.webhook_tasks``（``new_token_secret`` / ``PAT_TOKEN_PREFIX`` 归属
内核 :mod:`common.core.auth`）；内核契约 ``apply_grant_fields`` /
``apply_grant_row_scope`` / ``publish_api_quota_warning`` 的实现归属身份域
（经 :mod:`identity.contracts` 再导出，提供方契约面归本模块，保持单向依赖与对象
``is`` 恒等）。本模块只做 PEP 562 惰性同源再导出（不复制实现，顶层零业务 import）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "ABSENT_APPLICATION_SECRET_HASH",  # noqa: F822
    "APP_TOKEN_PREFIX",  # noqa: F822
    "AUTH_CODE_TTL_SECONDS",  # noqa: F822
    "CALLBACK_PROBE_TOTAL_BUDGET_SECONDS",  # noqa: F822
    "CALLBACK_TIMEOUT_SECONDS",  # noqa: F822
    "CLIENT_SECRET_PREFIX",  # noqa: F822
    "CODE_CACHE_KEY",  # noqa: F822
    "EVENT_CATALOG",  # noqa: F822
    "MAX_ATTEMPTS",  # noqa: F822
    "OAUTH_ACCESS_PREFIX",  # noqa: F822
    "OAUTH_REFRESH_PREFIX",  # noqa: F822
    "PAT_TOKEN_PREFIX",  # noqa: F822
    "PKCE_METHODS",  # noqa: F822
    "REFRESH_TOKEN_TTL_SECONDS",  # noqa: F822
    "RETRY_BASE_SECONDS",  # noqa: F822
    "RETRY_MAX_SECONDS",  # noqa: F822
    "SWEEP_BATCH_LIMIT",  # noqa: F822
    "application_token_expires_at",  # noqa: F822
    "application_token_expiry",  # noqa: F822
    "application_usage_stats",  # noqa: F822
    "apply_grant_fields",  # noqa: F822
    "apply_grant_row_scope",  # noqa: F822
    "build_callback_secret",  # noqa: F822
    "build_client_credentials",  # noqa: F822
    "build_payload",  # noqa: F822
    "consume_authorize_code",  # noqa: F822
    "decrypt_secret",  # noqa: F822
    "dispatch_deliver_webhook",  # noqa: F822
    "dispatch_deliveries",  # noqa: F822
    "emit_webhook_event",  # noqa: F822
    "encrypt_secret",  # noqa: F822
    "event_catalog_payload",  # noqa: F822
    "exchange_authorization_code",  # noqa: F822
    "get_event_label",  # noqa: F822
    "issue_access_token",  # noqa: F822
    "issue_application_token",  # noqa: F822
    "issue_authorize_code",  # noqa: F822
    "issue_oauth_access_token",  # noqa: F822
    "issue_oauth_refresh_token",  # noqa: F822
    "loopback_allowed",  # noqa: F822
    "narrow_scopes",  # noqa: F822
    "new_token_secret",  # noqa: F822
    "outbound_allowed_hosts",  # noqa: F822
    "peek_authorize_code",  # noqa: F822
    "publish_api_quota_warning",  # noqa: F822
    "resolve_requested_scopes",  # noqa: F822
    "revoke_application_tokens",  # noqa: F822
    "revoke_granted_token",  # noqa: F822
    "rotate_refresh_token",  # noqa: F822
    "send_test_callback",  # noqa: F822
    "send_test_delivery",  # noqa: F822
    "sign_payload",  # noqa: F822
    "token_payload",  # noqa: F822
    "validate_authorize_request",  # noqa: F822
    "validate_events",  # noqa: F822
    "validate_url",  # noqa: F822
    "verify_application_credentials",  # noqa: F822
    "verify_pkce",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块
_LAZY_EXPORTS = {
    "ABSENT_APPLICATION_SECRET_HASH": "open_platform.services.open_platform",
    "CALLBACK_PROBE_TOTAL_BUDGET_SECONDS": "open_platform.services.open_platform",
    "CALLBACK_TIMEOUT_SECONDS": "open_platform.services.open_platform",
    "CLIENT_SECRET_PREFIX": "open_platform.services.open_platform",
    "application_usage_stats": "open_platform.services.open_platform",
    "build_callback_secret": "open_platform.services.open_platform",
    "build_client_credentials": "open_platform.services.open_platform",
    "send_test_callback": "open_platform.services.open_platform",
    "verify_application_credentials": "open_platform.services.open_platform",
    "APP_TOKEN_PREFIX": "open_platform.services.token_issue",
    "OAUTH_ACCESS_PREFIX": "open_platform.services.token_issue",
    "PAT_TOKEN_PREFIX": "open_platform.services.token_issue",
    "application_token_expires_at": "open_platform.services.token_issue",
    "issue_access_token": "open_platform.services.token_issue",
    "issue_application_token": "open_platform.services.token_issue",
    "new_token_secret": "common.core.auth",
    "revoke_application_tokens": "open_platform.services.token_issue",
    "AUTH_CODE_TTL_SECONDS": "open_platform.services.open_oauth",
    "CODE_CACHE_KEY": "open_platform.services.open_oauth",
    "OAUTH_REFRESH_PREFIX": "open_platform.services.open_oauth",
    "PKCE_METHODS": "open_platform.services.open_oauth",
    "REFRESH_TOKEN_TTL_SECONDS": "open_platform.services.open_oauth",
    "application_token_expiry": "open_platform.services.open_oauth",
    "consume_authorize_code": "open_platform.services.open_oauth",
    "exchange_authorization_code": "open_platform.services.open_oauth",
    "issue_authorize_code": "open_platform.services.open_oauth",
    "issue_oauth_access_token": "open_platform.services.open_oauth",
    "issue_oauth_refresh_token": "open_platform.services.open_oauth",
    "narrow_scopes": "open_platform.services.open_oauth",
    "peek_authorize_code": "open_platform.services.open_oauth",
    "resolve_requested_scopes": "open_platform.services.open_oauth",
    "revoke_granted_token": "open_platform.services.open_oauth",
    "rotate_refresh_token": "open_platform.services.open_oauth",
    "token_payload": "open_platform.services.open_oauth",
    "validate_authorize_request": "open_platform.services.open_oauth",
    "verify_pkce": "open_platform.services.open_oauth",
    "EVENT_CATALOG": "open_platform.services.webhook",
    "MAX_ATTEMPTS": "open_platform.services.webhook",
    "RETRY_BASE_SECONDS": "open_platform.services.webhook",
    "RETRY_MAX_SECONDS": "open_platform.services.webhook",
    "build_payload": "open_platform.services.webhook",
    "decrypt_secret": "open_platform.services.webhook",
    "dispatch_deliveries": "open_platform.services.webhook",
    "emit_webhook_event": "open_platform.services.webhook",
    "encrypt_secret": "open_platform.services.webhook",
    "event_catalog_payload": "open_platform.services.webhook",
    "get_event_label": "open_platform.services.webhook",
    "loopback_allowed": "open_platform.services.webhook",
    "outbound_allowed_hosts": "open_platform.services.webhook",
    "send_test_delivery": "open_platform.services.webhook",
    "sign_payload": "open_platform.services.webhook",
    "validate_events": "open_platform.services.webhook",
    "validate_url": "open_platform.services.webhook",
    "SWEEP_BATCH_LIMIT": "open_platform.webhook_tasks",
    "dispatch_deliver_webhook": "open_platform.webhook_tasks",
    # 内核契约缝（提供方契约面归开放平台包；实现仍留身份域，经 identity.contracts 同源再导出）
    "apply_grant_fields": "identity.contracts",
    "apply_grant_row_scope": "identity.contracts",
    "publish_api_quota_warning": "identity.contracts",
}


if TYPE_CHECKING:
    from common.core.auth import new_token_secret as new_token_secret
    from identity.contracts import apply_grant_fields as apply_grant_fields
    from identity.contracts import apply_grant_row_scope as apply_grant_row_scope
    from identity.contracts import publish_api_quota_warning as publish_api_quota_warning
    from open_platform.services.open_oauth import (
        AUTH_CODE_TTL_SECONDS as AUTH_CODE_TTL_SECONDS,
    )
    from open_platform.services.open_oauth import (
        CODE_CACHE_KEY as CODE_CACHE_KEY,
    )
    from open_platform.services.open_oauth import (
        OAUTH_REFRESH_PREFIX as OAUTH_REFRESH_PREFIX,
    )
    from open_platform.services.open_oauth import (
        PKCE_METHODS as PKCE_METHODS,
    )
    from open_platform.services.open_oauth import (
        REFRESH_TOKEN_TTL_SECONDS as REFRESH_TOKEN_TTL_SECONDS,
    )
    from open_platform.services.open_oauth import (
        application_token_expiry as application_token_expiry,
    )
    from open_platform.services.open_oauth import (
        consume_authorize_code as consume_authorize_code,
    )
    from open_platform.services.open_oauth import (
        exchange_authorization_code as exchange_authorization_code,
    )
    from open_platform.services.open_oauth import (
        issue_authorize_code as issue_authorize_code,
    )
    from open_platform.services.open_oauth import (
        issue_oauth_access_token as issue_oauth_access_token,
    )
    from open_platform.services.open_oauth import (
        issue_oauth_refresh_token as issue_oauth_refresh_token,
    )
    from open_platform.services.open_oauth import (
        narrow_scopes as narrow_scopes,
    )
    from open_platform.services.open_oauth import (
        peek_authorize_code as peek_authorize_code,
    )
    from open_platform.services.open_oauth import (
        resolve_requested_scopes as resolve_requested_scopes,
    )
    from open_platform.services.open_oauth import (
        revoke_granted_token as revoke_granted_token,
    )
    from open_platform.services.open_oauth import (
        rotate_refresh_token as rotate_refresh_token,
    )
    from open_platform.services.open_oauth import (
        token_payload as token_payload,
    )
    from open_platform.services.open_oauth import (
        validate_authorize_request as validate_authorize_request,
    )
    from open_platform.services.open_oauth import (
        verify_pkce as verify_pkce,
    )
    from open_platform.services.open_platform import (
        ABSENT_APPLICATION_SECRET_HASH as ABSENT_APPLICATION_SECRET_HASH,
    )
    from open_platform.services.open_platform import (
        CALLBACK_PROBE_TOTAL_BUDGET_SECONDS as CALLBACK_PROBE_TOTAL_BUDGET_SECONDS,
    )
    from open_platform.services.open_platform import (
        CALLBACK_TIMEOUT_SECONDS as CALLBACK_TIMEOUT_SECONDS,
    )
    from open_platform.services.open_platform import (
        CLIENT_SECRET_PREFIX as CLIENT_SECRET_PREFIX,
    )
    from open_platform.services.open_platform import (
        application_usage_stats as application_usage_stats,
    )
    from open_platform.services.open_platform import (
        build_callback_secret as build_callback_secret,
    )
    from open_platform.services.open_platform import (
        build_client_credentials as build_client_credentials,
    )
    from open_platform.services.open_platform import (
        send_test_callback as send_test_callback,
    )
    from open_platform.services.open_platform import (
        verify_application_credentials as verify_application_credentials,
    )
    from open_platform.services.token_issue import (
        APP_TOKEN_PREFIX as APP_TOKEN_PREFIX,
    )
    from open_platform.services.token_issue import (
        OAUTH_ACCESS_PREFIX as OAUTH_ACCESS_PREFIX,
    )
    from open_platform.services.token_issue import (
        PAT_TOKEN_PREFIX as PAT_TOKEN_PREFIX,
    )
    from open_platform.services.token_issue import (
        application_token_expires_at as application_token_expires_at,
    )
    from open_platform.services.token_issue import (
        issue_access_token as issue_access_token,
    )
    from open_platform.services.token_issue import (
        issue_application_token as issue_application_token,
    )
    from open_platform.services.token_issue import (
        revoke_application_tokens as revoke_application_tokens,
    )
    from open_platform.services.webhook import (
        EVENT_CATALOG as EVENT_CATALOG,
    )
    from open_platform.services.webhook import (
        MAX_ATTEMPTS as MAX_ATTEMPTS,
    )
    from open_platform.services.webhook import (
        RETRY_BASE_SECONDS as RETRY_BASE_SECONDS,
    )
    from open_platform.services.webhook import (
        RETRY_MAX_SECONDS as RETRY_MAX_SECONDS,
    )
    from open_platform.services.webhook import (
        build_payload as build_payload,
    )
    from open_platform.services.webhook import (
        decrypt_secret as decrypt_secret,
    )
    from open_platform.services.webhook import (
        dispatch_deliveries as dispatch_deliveries,
    )
    from open_platform.services.webhook import (
        emit_webhook_event as emit_webhook_event,
    )
    from open_platform.services.webhook import (
        encrypt_secret as encrypt_secret,
    )
    from open_platform.services.webhook import (
        event_catalog_payload as event_catalog_payload,
    )
    from open_platform.services.webhook import (
        get_event_label as get_event_label,
    )
    from open_platform.services.webhook import (
        loopback_allowed as loopback_allowed,
    )
    from open_platform.services.webhook import (
        outbound_allowed_hosts as outbound_allowed_hosts,
    )
    from open_platform.services.webhook import (
        send_test_delivery as send_test_delivery,
    )
    from open_platform.services.webhook import (
        sign_payload as sign_payload,
    )
    from open_platform.services.webhook import (
        validate_events as validate_events,
    )
    from open_platform.services.webhook import (
        validate_url as validate_url,
    )
    from open_platform.webhook_tasks import SWEEP_BATCH_LIMIT as SWEEP_BATCH_LIMIT
    from open_platform.webhook_tasks import dispatch_deliver_webhook as dispatch_deliver_webhook


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
