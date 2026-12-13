# -*- coding: utf-8 -*-
"""OAuth2 / OIDC 通用 provider：配置读取与校验、state 一次性校验、token/userinfo 交换。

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

import secrets
import time
from typing import Any
from urllib.parse import urlencode

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from common.cache.storage import atomic_get_delete
from common.utils import constant_time_equals, get_logger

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

# state 有效期（秒）：登录跳转通常在 1 分钟内完成，5 分钟足够且限制重放窗口
OAUTH_STATE_TTL = 300
STATE_CACHE_KEY = "oauth_state_{state}"
# 「绑定意图」state 走独立键空间：与登录 state 互不可用（登录不得触发绑定，反之亦然）。
# 载荷携带发起人 pk，回调据此校验归属后才建立绑定
BIND_STATE_CACHE_KEY = "oauth_bind_state_{state}"
# OIDC 的 nonce（防 id_token 重放）与 state 绑定存续：授权请求下发、回调时校验后即失效
NONCE_CACHE_KEY = "oauth_nonce_{state}"
# 登录 state 与浏览器会话绑定的 Cookie 名：authorize 时随响应下发，回调时校验
# 一致性（值本身是一次性随机串，非凭据；HttpOnly + SameSite=Lax——IdP 回调是
# 顶级 GET 导航，Lax 会随请求发送）。缺失或不一致即拒绝，防「登录 CSRF」：
# 攻击者拿自己未消费的 (code, state) 诱导受害者浏览器访问回调，也无法让
# 受害者浏览器带上攻击者的 state Cookie。
OAUTH_STATE_COOKIE = "xadmin_oauth_state"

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


def issue_state(provider_key: str) -> str:
    """生成一次性 state（与 provider 绑定，防跨 provider 重放）。"""
    state = secrets.token_urlsafe(32)
    cache.set(STATE_CACHE_KEY.format(state=state), provider_key, OAUTH_STATE_TTL)
    return state


def consume_state(state: str) -> str | None:
    """原子消费登录 state：返回其绑定的 provider key；已使用/过期/并发重放返回 None。

    原子「读即删」（互斥标记）：并发的两个回调只有一方能拿到值，
    杜绝「get 后 delete 前」的重放窗口。
    """
    if not state:
        return None
    typed_value: str | None = atomic_get_delete(STATE_CACHE_KEY.format(state=state))
    return typed_value


def issue_bind_state(provider_key: str, user_pk: Any) -> str:
    """生成「绑定意图」的一次性 state（载荷含发起人 pk，回调据此绑定到本人）。

    与登录 state 用不同键空间：即使 state 泄露，也不能把登录流程变成绑定流程。
    """
    state = secrets.token_urlsafe(32)
    cache.set(
        BIND_STATE_CACHE_KEY.format(state=state),
        {"provider": provider_key, "user_pk": str(user_pk)},
        OAUTH_STATE_TTL,
    )
    return state


def peek_bind_state(state: str) -> dict[str, Any] | None:
    """只读绑定 state（不删除）：回调先校验登录态，通过后再原子消费。"""
    if not state:
        return None
    payload = cache.get(BIND_STATE_CACHE_KEY.format(state=state))
    return payload if isinstance(payload, dict) else None


def consume_bind_state(state: str) -> dict[str, Any] | None:
    """原子消费绑定 state：返回载荷 ``{provider, user_pk}``；已使用/过期返回 None。

    绑定意图另有归属校验（载荷 pk == 当前登录用户，见回调视图），双保险。
    """
    if not state:
        return None
    payload = atomic_get_delete(BIND_STATE_CACHE_KEY.format(state=state))
    return payload if isinstance(payload, dict) else None


def issue_nonce(state: str) -> str:
    """生成 OIDC nonce（与 state 绑定，回调校验后即失效；防 id_token 重放）。"""
    nonce = secrets.token_urlsafe(24)
    cache.set(NONCE_CACHE_KEY.format(state=state), nonce, OAUTH_STATE_TTL)
    return nonce


def consume_nonce(state: str) -> str | None:
    """原子消费 nonce：一次性；未下发（非 OIDC）/已使用/过期返回 None。"""
    if not state:
        return None
    typed_value: str | None = atomic_get_delete(NONCE_CACHE_KEY.format(state=state))
    return typed_value


def set_state_cookie(response: Any, state: str, secure: bool = False) -> None:
    """登录 state 写入浏览器会话 Cookie（与发起授权的浏览器绑定）。

    仅在登录 authorize 下发；回调校验一致后才消费 state。
    """
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        state,
        max_age=OAUTH_STATE_TTL,
        httponly=True,
        samesite="Lax",
        secure=secure,
    )


def clear_state_cookie(response: Any) -> None:
    """清除 state Cookie（回调完成后，避免遗留无效值）。"""
    response.delete_cookie(OAUTH_STATE_COOKIE, samesite="Lax")


def check_state_cookie(request: Any, state: str | None) -> bool:
    """回调侧校验：query 的 state 必须与本浏览器会话 Cookie 中的值一致。"""
    if not state:
        return False
    cookie_state = request.COOKIES.get(OAUTH_STATE_COOKIE)
    if not cookie_state:
        return False
    return constant_time_equals(cookie_state, state)


def build_authorize_url(provider: dict[str, Any], redirect_uri: str, state: str, nonce: str | None = None) -> str:
    from identity.utils.oauth_flavors import build_flavor_authorize_url

    # IM flavor 参数形状不同（企微 appid/agentid、飞书 app_id）；返回 None 表示
    # 与标准形状一致（含钉钉），落回通用构造
    flavor_url = build_flavor_authorize_url(provider, redirect_uri, state)
    if flavor_url:
        typed_value: str = flavor_url
        return typed_value
    params = {
        "response_type": "code",
        "client_id": provider.get("client_id"),
        "redirect_uri": redirect_uri,
        "scope": provider.get("scope") or "",
        "state": state,
        "nonce": nonce,
    }
    separator = "&" if "?" in provider["authorize_url"] else "?"
    return f"{provider['authorize_url']}{separator}{urlencode({k: v for k, v in params.items() if v})}"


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


def exchange_code(provider: dict[str, Any], code: str, redirect_uri: str, http_client: Any = None) -> dict[str, Any]:
    """授权码换 token；失败统一抛 `OAuthError`（不回显 IdP 原始报文）。

    IM flavor（钉钉/企微/飞书）由适配器处理；返回 None 落回通用表单换码。
    """
    from identity.utils.oauth_flavors import exchange_flavor_code

    adapted = exchange_flavor_code(provider, code, redirect_uri, http_client)
    if adapted is not None:
        typed_value: dict[str, Any] = adapted
        return typed_value
    try:
        response = _post(
            provider["token_url"],
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": provider.get("client_id"),
                "client_secret": provider.get("client_secret"),
            },
            http_client=http_client,
        )
        payload = response.json() if hasattr(response, "json") else {}
    except Exception as exc:  # noqa: BLE001 网络/解析异常对调用方语义相同
        logger.warning(f"oauth token exchange failed. provider:{provider.get('key')} error:{exc}")
        raise OAuthError(_("Failed to contact the identity provider")) from exc

    if not payload.get("access_token"):
        logger.warning(f"oauth token exchange rejected. provider:{provider.get('key')}")
        raise OAuthError(_("The identity provider rejected the login request"))
    return payload


def fetch_userinfo(provider: dict[str, Any], token_payload: dict[str, Any], http_client: Any = None) -> dict[str, Any]:
    """取用户信息；失败或缺少 subject 时抛 `OAuthError`。

    :param token_payload: `exchange_code` 的返回（oauth2 用 access_token；
        企微的 userid 也在其中——两步式协议下身份已在换码步确定）
    """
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
