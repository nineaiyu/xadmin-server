# -*- coding: utf-8 -*-
"""OAuth2 / OIDC 通用 provider 门面：配置读取与校验、state/换码入口、出站口径与探测。

**模块划分**（本文件保持公开入口与 ``identity.utils.oauth.<name>`` 导入面不变）：

- 配置：``get_providers`` / ``get_provider`` / ``validate_providers`` / ``mask_providers``；
- 出站：``_pinned_request`` / ``_post`` / ``_get`` / ``probe_authorize_endpoint``；
- 流程：一次性 state / nonce / 浏览器会话绑定 / 授权地址构造 / 授权码换 token，
  实现见 ``identity.utils.oauth_flow``（此处按原样再导出）；
- 用户信息归一：subject 解析与唯一用户名生成，实现见 ``identity.utils.oauth_profile``。

**安全口径**：

- provider 配置进 SystemConfig（`OAUTH_PROVIDERS`，默认 `[]` = 整体休眠），
  列表接口回传时 `client_secret` 一律掩码，密钥不出服务端；
- state 一次性（原子「读即删」+ 5 分钟 TTL），且登录 state 与发起授权的浏览器
  会话绑定（HttpOnly Cookie，回调校验一致性，防登录 CSRF）；
- 与 IdP 的交互全部走**可注入的 http 客户端**，单测可完全离线覆盖（含异常分支）；
- IdP 原始报文不回显给前端，所有失败统一映射为可读业务文案；
- 出站目标统一经 `packages/xadmin-common/common/utils/outbound.py` 口径（与 Webhook / AI base_url / MCP /
  开放平台回调同源）：写入侧 https 强制 + 地址归属校验（IP 字面量拒绝私网 /
  link-local / 元数据地址），发送侧固定解析连接（私网 / 环回 / link-local 拒绝，
  `OUTBOUND_ALLOWED_HOSTS` 登记放行），消除「校验一次解析、连接又解析一次」窗口。
"""

from typing import Any

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger
from identity.utils.oauth_flow import (  # noqa: F401 流程层拆出后保持既有导入面
    BIND_STATE_CACHE_KEY,
    NONCE_CACHE_KEY,
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL,
    STATE_CACHE_KEY,
    build_authorize_url,
    check_state_cookie,
    clear_state_cookie,
    consume_bind_state,
    consume_nonce,
    consume_state,
    exchange_code,
    issue_bind_state,
    issue_nonce,
    issue_state,
    peek_bind_state,
    set_state_cookie,
)
from identity.utils.oauth_profile import (  # noqa: F401 用户信息归一拆出后保持既有导入面
    fetch_userinfo,
    make_unique_username,
    now_timestamp,
    resolve_subject,
)

logger = get_logger(__name__)


class OAuthError(Exception):
    """第三方登录流程中的可读业务错误。

    只带面向用户的文案：IdP 的原始报文（含 client_id / token 片段）一律不回显。
    """

    def __init__(self, detail: Any) -> None:
        self.detail = detail
        super().__init__(str(detail))


__all__ = [
    "OAUTH_STATE_COOKIE",
    "OAUTH_STATE_TTL",
    "OAuthError",
    "build_authorize_url",
    "check_state_cookie",
    "clear_state_cookie",
    "consume_bind_state",
    "peek_bind_state",
    "consume_nonce",
    "consume_state",
    "exchange_code",
    "fetch_userinfo",
    "get_provider",
    "get_providers",
    "issue_bind_state",
    "issue_nonce",
    "issue_state",
    "mask_providers",
    "make_unique_username",
    "probe_authorize_endpoint",
    "resolve_subject",
    "set_state_cookie",
    "validate_providers",
]

# 配置项的必填/可选键
REQUIRED_KEYS = ("key", "name", "client_id", "authorize_url", "token_url", "userinfo_url")
OPTIONAL_DEFAULTS = {
    "scope": "openid profile email",
    "subject_field": "sub",
    "enabled": False,
    "auto_create": False,
    # ---- 标准 OIDC（flavor=oidc）----
    "issuer": "",  # discovery 基址（同时作为 id_token 的 iss 校验值）
    "discovery_url": "",  # 显式覆盖 discovery 地址（缺省 {issuer}/.well-known/openid-configuration）
    "jwks_uri": "",  # 显式覆盖 JWKS 地址（缺省取 discovery 的 jwks_uri）
    "groups_field": "groups",  # 组 claim 名（组 → 角色映射的取值键）
    "group_role_map": {},  # 组名 → 角色 code（口径同 LDAP_GROUP_ROLE_MAP：只增删映射内角色）
    "nickname_claim": "name",  # claims → 本地资料字段映射
    "email_claim": "email",
    "phone_claim": "phone_number",
}


def _config_providers() -> Any:
    from common.core.config import SysConfig

    return SysConfig.OAUTH_PROVIDERS or []


def get_providers(enabled_only: bool = False) -> list[dict[str, Any]]:
    """读取 provider 配置；`enabled_only=True` 时只返回已启用且配置完整的。

    flavor 预设合并优先级：显式配置 > flavor 官方端点预设 > 通用默认值
    （IM flavor 管理员只需填应用三元组）。

    「配置完整」= flavor 必填键（FLAVOR_REQUIRED_KEYS，通用 oauth2 兜底
    key/name/client_id/client_secret）全部非空：缺 client_secret 等必填项的
    provider 授权流程必然失败，不再下发到登录页（避免「显示入口但点了就失败」）。
    """
    from identity.utils.oauth_flavors import FLAVOR_PRESETS, FLAVOR_REQUIRED_KEYS

    providers = []
    for item in _config_providers():
        if not isinstance(item, dict):
            continue
        flavor = item.get("flavor") or "oauth2"
        provider = {**OPTIONAL_DEFAULTS, **FLAVOR_PRESETS.get(flavor, {}), **item, "flavor": flavor}
        if enabled_only:
            required = FLAVOR_REQUIRED_KEYS.get(flavor, ("key", "name", "client_id", "client_secret"))
            if not provider.get("enabled") or not all(provider.get(key) for key in required):
                continue
        providers.append(provider)
    return providers


def get_provider(key: str, enabled_only: bool = True) -> dict[str, Any] | None:
    for provider in get_providers(enabled_only=enabled_only):
        if provider.get("key") == key:
            return provider
    return None


def validate_providers(value: Any) -> list[dict[str, Any]]:
    """写入侧校验：结构、必填键、key 唯一、URL 必须 https、启用时 secret 非空。

    配置错误必须在**保存时**挡住，否则会让每个用户都撞到一个看不懂的回调错误。
    IM flavor 的 URL 有官方预设可不填，https 只校验显式配置的 URL。

    URL 校验走 `packages/xadmin-common/common/utils/outbound.py` 统一口径（Webhook / AI base_url / MCP /
    开放平台回调同源）：https 强制（换码携带 `client_secret`，http 不放行，仅
    loopback 联调例外），IP 字面量按归属校验拒绝私网 / link-local / 元数据地址；
    域名写入侧不解析（内网 IdP 可能仅对服务端 DNS 可见），归属校验留到发送侧。
    """
    from common.utils.outbound import (
        OutboundBlocked,
        loopback_allowed,
        outbound_allowed_hosts,
        validate_outbound_config_url,
    )
    from identity.utils.oauth_flavors import FLAVOR_PRESETS, FLAVOR_REQUIRED_KEYS

    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ValidationError(_("Invalid OAuth providers configuration"))

    seen = set()
    providers = []
    for item in value:
        if not isinstance(item, dict):
            raise ValidationError(_("Invalid OAuth providers configuration"))
        flavor = str(item.get("flavor") or "oauth2")
        if flavor != "oauth2" and flavor not in FLAVOR_PRESETS:
            raise ValidationError(_("Unknown OAuth provider flavor: {}").format(flavor))
        missing = [key for key in FLAVOR_REQUIRED_KEYS.get(flavor, REQUIRED_KEYS) if not item.get(key)]
        if missing:
            raise ValidationError(_("OAuth provider is missing required fields: {}").format(", ".join(missing)))
        key = str(item["key"])
        if key in seen:
            raise ValidationError(_("Duplicate OAuth provider key: {}").format(key))
        seen.add(key)

        for url_key in (
            "authorize_url",
            "token_url",
            "userinfo_url",
            "issuer",
            "discovery_url",
            "jwks_uri",
            "gettoken_url",
        ):
            url = str(item.get(url_key) or "")
            if not url:
                continue
            try:
                validate_outbound_config_url(
                    url,
                    allowed_hosts=outbound_allowed_hosts(),
                    allow_http_whitelist=False,
                    allow_loopback=loopback_allowed(),
                    scheme_message=_("OAuth provider url must use https: {}").format(url_key),
                )
            except OutboundBlocked as exc:
                raise ValidationError([str(message) for message in exc.messages]) from exc
        if item.get("enabled") and not item.get("client_secret"):
            raise ValidationError(_("Enabled OAuth provider requires client_secret"))
        if flavor == "oidc":
            # 端点来源：issuer / discovery_url（自动发现）或显式 authorize_url + token_url
            if not (
                item.get("issuer") or item.get("discovery_url") or (item.get("authorize_url") and item.get("token_url"))
            ):
                raise ValidationError(
                    _("OIDC provider requires issuer (discovery) or explicit authorize_url and token_url")
                )
            if not isinstance(item.get("group_role_map") or {}, dict):
                raise ValidationError(_("OIDC provider group_role_map must be an object"))
        providers.append({**OPTIONAL_DEFAULTS, **item})
    return providers


def mask_providers(providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """回传前掩码密钥：只保留是否配置（布尔），不泄露任何密钥字符。"""
    masked = []
    for provider in providers:
        item = dict(provider)
        item["client_secret_configured"] = bool(provider.get("client_secret"))
        item.pop("client_secret", None)
        masked.append(item)
    return masked


def _outbound_allowed_hosts() -> tuple[Any, ...]:
    """发送侧出站白名单（与 Webhook / AI / MCP 同源：``OUTBOUND_ALLOWED_HOSTS``）。"""
    from common.utils.outbound import outbound_allowed_hosts

    typed_value: tuple[Any, ...] = outbound_allowed_hosts()
    return typed_value


def _pinned_request(method: str, url: str, **kwargs: Any) -> Any:
    """生产路径出站请求：与 Webhook / AI / MCP 同口径走 ``pinned_request``——
    发送侧严格校验归属（私网 / 环回 / link-local 拒绝，``OUTBOUND_ALLOWED_HOSTS``
    放行）并把连接固定为已校验 IP，消除 DNS rebinding 窗口；flavor 适配器共用。"""
    from common.utils.outbound import loopback_allowed, pinned_request

    return pinned_request(
        method,
        url,
        allow_private=False,
        allow_loopback=loopback_allowed(),
        allowed_hosts=_outbound_allowed_hosts(),
        **kwargs,
    )


def _post(url: Any, data: Any, timeout: Any = 10, http_client: Any = None) -> Any:
    """出站 POST：注入客户端（测试离线桩）原样调用；生产路径见 ``_pinned_request``。"""
    if http_client is not None:
        return http_client.post(url, data=data, timeout=timeout)
    return _pinned_request("POST", url, data=data, timeout=timeout)


def _get(url: Any, headers: Any, timeout: Any = 10, http_client: Any = None) -> Any:
    """出站 GET：口径同 ``_post``（userinfo / OIDC discovery / JWKS 共用）。"""
    if http_client is not None:
        return http_client.get(url, headers=headers, timeout=timeout)
    return _pinned_request("GET", url, headers=headers, timeout=timeout)


def probe_authorize_endpoint(provider: dict[str, Any], timeout: int = 8) -> dict[str, Any]:
    """探测授权端点可达性（非 OIDC provider 的「连通性测试」）。

    只发一次 GET 且不跟随重定向（3xx 原样返回）：拿到任何 HTTP 响应即视为
    可达，状态码回传供管理员判断；网络异常统一抛 `OAuthError`（不回显原始异常）。
    """
    url = str((provider or {}).get("authorize_url") or "")
    if not url:
        raise OAuthError(_("OAuth provider is missing required fields: authorize_url"))
    try:
        response = _pinned_request("GET", url, timeout=timeout, max_redirects=0)
    except Exception as exc:  # noqa: BLE001 网络异常对调用方语义相同
        logger.warning(f"oauth authorize endpoint probe failed. provider:{provider.get('key')} error:{exc}")
        raise OAuthError(_("Failed to contact the identity provider")) from exc
    return {"authorize_url": url, "status_code": int(getattr(response, "status_code", 0) or 0)}
