# -*- coding: utf-8 -*-
"""第三方登录：userinfo 归一（subject 解析）与本地账号命名。

**安全口径**（拆分不改变语义）：

- userinfo 缺失或取不到 subject 即抛可读业务错误（fail-closed，不建号、不绑定的前置条件）；
- 建号用户名按 ``provider_subject`` 规则生成，不与 IdP 用户名对齐（防命名劫持），
  且回收站（软删）用户名仍占唯一约束，查重必须穿透软删管理器；
- 出站 GET 统一经 ``identity.utils.oauth._get``（固定解析连接 + 地址归属校验），
  单测注入 http 客户端即可完全离线覆盖。
"""

import time
from typing import Any

from django.utils.translation import gettext_lazy as _

from common.utils import get_logger

logger = get_logger(__name__)


def fetch_userinfo(provider: dict[str, Any], token_payload: dict[str, Any], http_client: Any = None) -> dict[str, Any]:
    """取用户信息；失败或缺少 subject 时抛 `OAuthError`。

    :param token_payload: `exchange_code` 的返回（oauth2 用 access_token；
        企微的 userid 也在其中——两步式协议下身份已在换码步确定）
    """
    from identity.utils.oauth import OAuthError, _get
    from identity.utils.oauth_flavors import fetch_flavor_userinfo

    adapted = fetch_flavor_userinfo(provider, token_payload, http_client)
    if adapted is not None:
        typed_value: dict[str, Any] = adapted
        return typed_value
    try:
        response = _get(
            provider["userinfo_url"],
            {"Authorization": f"Bearer {token_payload.get('access_token')}"},
            http_client=http_client,
        )
        payload = response.json() if hasattr(response, "json") else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"oauth userinfo failed. provider:{provider.get('key')} error:{exc}")
        raise OAuthError(_("Failed to contact the identity provider")) from exc

    if not isinstance(payload, dict) or not resolve_subject(provider, payload):
        raise OAuthError(_("The identity provider returned incomplete user information"))
    return payload


def resolve_subject(provider: dict[str, Any], userinfo: dict[str, Any]) -> str:
    """按 `subject_field`（默认 sub）取 IdP 唯一标识。"""
    field = provider.get("subject_field") or "sub"
    return str(userinfo.get(field) or "")


def make_unique_username(provider_key: str, subject: str) -> str:
    """按 `provider_subject` 规则生成唯一用户名（不做 IdP 用户名对齐，防命名劫持）。"""
    from identity.models import UserInfo

    base = f"{provider_key}_{subject}"[:30]
    username = base
    index = 1
    # 回收站用户名仍占唯一约束：只查活动行会在命中软删账号时建号 500
    while UserInfo.all_objects.filter(username=username).exists():
        index += 1
        username = f"{base[: 30 - len(str(index))]}_{index}"
    return username


def now_timestamp() -> int:
    return int(time.time())
