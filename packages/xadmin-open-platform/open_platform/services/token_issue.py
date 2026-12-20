#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""PAT 凭证签发服务：个人令牌 / 开放平台应用凭证 / OAuth 访问凭证同源。

``PAT_TOKEN_PREFIX`` 与 ``new_token_secret`` 归属内核 :mod:`common.core.auth`（个人访问
令牌是内核身份能力，不随开放平台包摘除），本模块同源再导出保持既有导入面与对象恒等。
三类凭证此前各自实现「明文前缀 + 随机串 → sha256 哈希 + 截断前缀 + create」
（个人令牌在序列化器、应用凭证与 OAuth 访问凭证在视图模块），签发口径统一
收口到本模块：

- 明文只在签发响应返回一次（哈希落库不可回读）；
- 应用维度凭证（client-credentials 换发 / OAuth access）过期时间 =
  min(应用 TTL 截止, 应用有效期)；均未设置为永不过期；
- 轮换 = 失效旧凭证再签发（明文不可回读，无「复用」语义）。
"""

from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from common.core.auth import PAT_TOKEN_PREFIX as PAT_TOKEN_PREFIX
from common.core.auth import new_token_secret as new_token_secret
from identity.contracts import OAuthRefreshToken, PersonalAccessToken

#: 开放平台应用凭证前缀（client-credentials 换发）
APP_TOKEN_PREFIX = "apst"
#: OAuth「代表用户」访问凭证前缀
OAUTH_ACCESS_PREFIX = "aoat"


def application_token_expires_at(application: Any) -> Any:
    """应用维度凭证过期时间：TTL 与应用有效期取更早者；均未设置为 None（永不过期）。"""
    expires_at = None
    if application.token_ttl_seconds:
        expires_at = timezone.now() + timedelta(seconds=application.token_ttl_seconds)
    if application.expired_at:
        expires_at = min(expires_at, application.expired_at) if expires_at else application.expired_at
    return expires_at


def issue_access_token(
    *,
    creator: Any,
    name: str,
    prefix: str = PAT_TOKEN_PREFIX,
    scopes: Any = None,
    ip_allowlist: Any = None,
    expired_at: Any = None,
    api_application: Any = None,
) -> tuple[PersonalAccessToken, str]:
    """签发一条 PAT 凭证，返回 (实例, 明文)。明文仅本次返回，不落库。"""
    raw_token, token_hash, token_prefix = new_token_secret(prefix)
    token = PersonalAccessToken.objects.create(
        name=name,
        token_hash=token_hash,
        token_prefix=token_prefix,
        scopes=list(scopes or []),
        ip_allowlist=list(ip_allowlist or []),
        expired_at=expired_at,
        api_application=api_application,
        creator=creator,
    )
    return token, raw_token


def revoke_application_tokens(application: Any) -> int:
    """失效应用全部有效凭证（应用停用 / 密钥重置 / 凭证轮换共用），返回失效条数。

    access（PAT 行）与应用范围（scope/IP/有效期）收紧同口径处理 OAuth refresh：
    只撤 access 时，refresh 仍可在 30 天内换发新 access，收紧等于没生效。
    """
    typed_value: int = PersonalAccessToken.objects.filter(api_application=application, is_active=True).update(
        is_active=False
    )
    OAuthRefreshToken.objects.filter(application=application, is_revoked=False).update(
        is_revoked=True, updated_time=timezone.now()
    )
    return typed_value


def issue_application_token(application: Any) -> tuple[PersonalAccessToken, str]:
    """为应用轮换一条凭证：失效旧凭证 → 新建（client-credentials 换发口径）。

    凭证 scope/IP 白名单/过期时间取应用当前配置；creator = 应用 owner，
    认证时以 owner 身份走既有 PAT 认证链。
    """
    with transaction.atomic():
        revoke_application_tokens(application)
        return issue_access_token(
            creator=application.creator,
            name=f"app:{application.client_id}",
            prefix=APP_TOKEN_PREFIX,
            scopes=application.scopes or [],
            ip_allowlist=application.ip_allowlist or [],
            expired_at=application_token_expires_at(application),
            api_application=application,
        )
