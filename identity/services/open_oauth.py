#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""兼容 shim：OAuth 授权码协议引擎已迁至 ``open_platform.services.open_oauth``。

保留本模块供既有 import 继续解析；实现经 ``open_platform.contracts`` 委托，
新增代码请直接从 ``open_platform.contracts`` 导入。
"""

from open_platform.contracts import (
    AUTH_CODE_TTL_SECONDS,
    CODE_CACHE_KEY,
    OAUTH_REFRESH_PREFIX,
    PKCE_METHODS,
    REFRESH_TOKEN_TTL_SECONDS,
    application_token_expiry,
    consume_authorize_code,
    exchange_authorization_code,
    issue_authorize_code,
    issue_oauth_access_token,
    issue_oauth_refresh_token,
    narrow_scopes,
    peek_authorize_code,
    resolve_requested_scopes,
    revoke_granted_token,
    rotate_refresh_token,
    token_payload,
    validate_authorize_request,
    verify_pkce,
)

__all__ = [
    "AUTH_CODE_TTL_SECONDS",
    "CODE_CACHE_KEY",
    "OAUTH_REFRESH_PREFIX",
    "PKCE_METHODS",
    "REFRESH_TOKEN_TTL_SECONDS",
    "application_token_expiry",
    "consume_authorize_code",
    "exchange_authorization_code",
    "issue_authorize_code",
    "issue_oauth_access_token",
    "issue_oauth_refresh_token",
    "narrow_scopes",
    "peek_authorize_code",
    "resolve_requested_scopes",
    "revoke_granted_token",
    "rotate_refresh_token",
    "token_payload",
    "validate_authorize_request",
    "verify_pkce",
]
