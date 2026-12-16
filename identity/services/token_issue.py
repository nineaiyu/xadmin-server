#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""兼容 shim：凭证签发服务已迁至 ``open_platform.services.token_issue``。

保留本模块供既有 import 继续解析；实现经 ``open_platform.contracts`` 委托，
新增代码请直接从 ``open_platform.contracts`` 导入。
"""

from open_platform.contracts import (
    APP_TOKEN_PREFIX,
    OAUTH_ACCESS_PREFIX,
    PAT_TOKEN_PREFIX,
    application_token_expires_at,
    issue_access_token,
    issue_application_token,
    new_token_secret,
    revoke_application_tokens,
)

__all__ = [
    "APP_TOKEN_PREFIX",
    "OAUTH_ACCESS_PREFIX",
    "PAT_TOKEN_PREFIX",
    "application_token_expires_at",
    "issue_access_token",
    "issue_application_token",
    "new_token_secret",
    "revoke_application_tokens",
]
