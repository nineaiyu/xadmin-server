# -*- coding: utf-8 -*-
"""第三方登录流程：一次性 state / nonce、浏览器会话绑定、授权地址构造与授权码换 token。

**安全口径**（与既有登录链路同源，拆分不改变语义）：

- 登录 state 与「绑定意图」state 键空间隔离（登录不得触发绑定，反之亦然），
  两者均一次性（原子「读即删」+ 5 分钟 TTL）；
- 登录 state 另与发起授权的浏览器会话绑定（HttpOnly + SameSite=Lax Cookie），
  回调侧一致性校验不一致（含缺失）即拒绝，防「登录 CSRF」；
- OIDC nonce 与 state 绑定存续，回调校验后即失效；授权阶段必下发，
  回调取不到即 fail-closed；
- 换码的出站请求统一经 ``identity.utils.oauth._post``（固定解析连接 + 地址归属校验），
  单测注入 http 客户端即可完全离线覆盖；失败统一映射为可读业务文案，不回显 IdP 报文。
"""

import secrets
from typing import Any
from urllib.parse import urlencode

from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from common.cache.storage import atomic_get_delete
from common.utils import constant_time_equals, get_logger

logger = get_logger(__name__)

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


def exchange_code(provider: dict[str, Any], code: str, redirect_uri: str, http_client: Any = None) -> dict[str, Any]:
    """授权码换 token；失败统一抛 `OAuthError`（不回显 IdP 原始报文）。

    IM flavor（钉钉/企微/飞书）由适配器处理；返回 None 落回通用表单换码。
    出站口径（固定解析连接 / 地址归属校验）留在门面模块 ``identity.utils.oauth``，
    这里按调用时解析，测试替换出站缝即对换码同样生效。
    """
    from identity.utils.oauth import OAuthError, _post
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
