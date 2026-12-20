#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""会话管理：登录登记、强制下线（按用户踢全部会话）、单会话下线、过期清理。

历史边界：send_logout_msg 只关 WS 连接并让前端本地登出，被踢用户的 access token
在剩余有效期内仍可调 API，且纯 HTTP 会话（未建 WS）不可枚举。本模块补齐：
- 用户级失效时间戳（force_logout_user，踢全部会话）；
- UserSession 登录登记 + token claim ``sid`` 绑定（单会话可精确失效）；
- 在线用户列表统一数据源（WS 会话按 channel 存活，HTTP 会话按 last_active 窗口）。
"""

from typing import Any

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.cache.storage import UserTokenRevokedCache
from common.utils import get_logger

logger = get_logger(__name__)


def filter_force_logout_targets(operator: Any, user_pks: Any) -> tuple[list[Any], list[dict[str, Any]]]:
    """超管会话只有超管能强制下线：返回 (允许处理的用户 pk, 被拒明细)。

    批量入口逐用户过滤并回传失败，避免「一个超管目标导致整批不可用」或
    「部分成功但前端只看到成功」。
    """
    from identity.models import UserInfo

    pks = list(dict.fromkeys(user_pks))
    if getattr(operator, "is_superuser", False) or not pks:
        return pks, []
    protected = set(UserInfo.objects.filter(pk__in=pks, is_superuser=True).values_list("pk", flat=True))
    if not protected:
        return pks, []
    allowed = [pk for pk in pks if pk not in protected]
    failures = [{"pk": str(pk), "reason": str(_("Cannot force logout a superuser"))} for pk in pks if pk in protected]
    return allowed, failures


def force_logout_user(user_pk: Any, operator: Any = None) -> Any:
    """强制某用户全部会话下线，返回被踢掉的 WS channel 数。

    ① 写用户级令牌失效时间戳：iat 早于该值的 access token 一律拒绝
      （ServerAccessToken.verify 校验，packages/xadmin-common/common/core/auth.py）；
    ② 拉黑该用户全部 refresh token，防止被踢后立刻刷新续命；
    ③ WS 推送 logout 消息并断开连接（前端收到即本地登出）；
    ④ 登记的 UserSession 全部置 OFFLINE（在线列表立即消失）。
    """
    return force_logout_users([user_pk], operator=operator)


def force_logout_users(user_pks: Any, operator: Any = None) -> int:
    """批量强制多个用户全部会话下线，返回被踢掉的 WS channel 总数。

    ``force_logout_user`` 的批量版：四步语义与逐用户执行一致，仅合并往返开销——
    ① 用户级令牌失效时间戳一次 set_many 写入（键 / 值 / TTL 同单用户口径）；
    ② refresh token 一次取回、批量插入黑名单（冲突行跳过，即 get_or_create 语义）；
    ③ 一次实时批量查询在线 channel，单次同步桥接内逐 channel 推送 logout 并退组；
    ④ 登记的 UserSession 一次批量置 OFFLINE（在线列表立即消失）。
    """
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

    from common.core.ws.presence import batch_send_logout_msg, get_online_users_layers
    from identity.models import UserSession

    pks = list(dict.fromkeys(user_pks))
    if not pks:
        return 0

    # ① 机器凭证一并失效：强制下线语义是「全部会话」，PAT/应用凭证不能继续访问
    from identity.models import PersonalAccessToken

    PersonalAccessToken.objects.filter(creator_id__in=pks, is_active=True).update(is_active=False)

    # ② 服务端 access token 失效（时间戳取当前秒；iat 与 exp 均为 epoch 秒）
    UserTokenRevokedCache.revoke_many(pks, int(timezone.now().timestamp()))

    # ② refresh token 全部拉黑（OutstandingToken 为登录/轮换全量签发记录）
    tokens = list(OutstandingToken.objects.filter(user_id__in=pks))
    if tokens:
        BlacklistedToken.objects.bulk_create(
            (BlacklistedToken(token=token) for token in tokens), ignore_conflicts=True, batch_size=500
        )

    # ③ 踢掉在线 WS 连接。use_snapshot=False：踢连接必须拿实时 channel 明细，
    # 不能吃展示快照的 5s 延迟
    layers = get_online_users_layers(pks, use_snapshot=False)
    batch_send_logout_msg(layers)
    channels = sum(len(channel_names) for channel_names in layers.values())

    # ④ 会话记录置离线（channel 已随 ③ 断开）
    UserSession.objects.filter(creator_id__in=pks, status=UserSession.Status.ONLINE).update(
        status=UserSession.Status.OFFLINE
    )
    logger.info("force logout %s users: %s channels, operator %s", len(pks), channels, operator)
    return channels


def revoke_user_credentials(user_pk: Any, operator: Any = None) -> dict[str, Any]:
    """用户凭证整体失效：JWT 会话（access/refresh）+ PAT + OAuth refresh。

    密码变更/重置后调用：旧 access 由用户级失效时间戳拒绝，refresh 拉黑，
    PAT 置停用；OAuth refresh 一并撤销（否则第三方应用仍可换发新 access，
    30 天有效期内改密等于没生效）；WS 在线连接与 UserSession 一并离线。
    """
    from identity.models import OAuthRefreshToken, PersonalAccessToken

    pats = PersonalAccessToken.objects.filter(creator_id=user_pk, is_active=True).update(is_active=False)
    oauth_refresh = OAuthRefreshToken.objects.filter(user_id=user_pk, is_revoked=False).update(
        is_revoked=True, updated_time=timezone.now()
    )
    channels = force_logout_user(user_pk, operator=operator)
    return {"pat": pats, "oauth_refresh": oauth_refresh, "channels": channels}


def enforce_session_limit(user: Any, limit: Any = None) -> Any:
    """并发会话上限（SECURITY_LOGIN_MAX_SESSIONS，0 = 不限）：超限踢最久未活跃会话。

    保留最近活跃的 limit 个会话（含本次刚登记的），多余会话写会话级失效标记
    （``SessionTokenRevokedCache``，其 access/refresh token 立即失效）并置 OFFLINE。
    返回被踢会话数；异常只告警不阻断登录主流程。
    """
    from django.conf import settings

    from common.cache.storage import SessionTokenRevokedCache
    from identity.models import UserSession

    limit = int(limit if limit is not None else (getattr(settings, "SECURITY_LOGIN_MAX_SESSIONS", 0) or 0))
    if limit <= 0:
        return 0
    sessions = list(UserSession.objects.filter(creator=user, status=UserSession.Status.ONLINE).order_by("-last_active"))
    stale = sessions[limit:]
    for session in stale:
        try:
            SessionTokenRevokedCache(session.pk).set_storage_cache(1)
            session.mark_offline()
        except Exception:  # noqa: BLE001 单条会话处置失败不影响其余
            logger.warning("enforce session limit failed. session:%s", session.pk, exc_info=True)
    if stale:
        logger.info("enforce session limit for user %s: kicked %s session(s)", user.pk, len(stale))
    return len(stale)


def register_user_session(request: Any, user: Any, login_type: Any, channel_name: Any = "") -> Any:
    """登录/WS 接入时登记会话，返回 UserSession 实例。

    元数据（ip/city/browser/system/agent）与登录日志（save_login_log）同口径
    取自 request；调用方对异常自行兜底——会话管理属附加能力，不影响登录主流程。
    登记后按并发会话上限收敛该用户历史会话。
    """
    from common.utils.ip import get_ip_city
    from common.utils.request import get_browser, get_os, get_request_ip, get_user_agent
    from identity.models import UserSession

    login_ip = get_request_ip(request) if request else ""
    session = UserSession.objects.create(
        creator=user,
        channel_name=channel_name or "",
        ipaddress=login_ip or "0.0.0.0",
        city=str(get_ip_city(login_ip) or _("Unknown")),
        browser=get_browser(request) if request else "",
        system=get_os(request) if request else "",
        agent=str(get_user_agent(request)) if request else "",
        login_type=login_type,
    )
    enforce_session_limit(user)
    return session


def bind_session_claim(refresh_token: Any, session_pk: Any) -> Any:
    """把会话 pk 写入 refresh token 自定义 claim ``sid``，返回 (refresh_str, access_str)。

    access 由 refresh 派生并继承自定义 claim；refresh 轮换（ROTATE_REFRESH_TOKENS）
    也保留 sid，因此单会话失效对续命后的新 token 同样生效。
    """
    refresh_token["sid"] = str(session_pk)
    return str(refresh_token), str(refresh_token.access_token)


def expire_stale_sessions() -> int:
    """把活跃窗口（SESSION_ONLINE_TIMEOUT）外的 HTTP 会话置 OFFLINE，返回处理行数。

    WS 会话不在此处置离线：其在线与否由 channel 存活决定（在线列表查询时判定），
    优雅断开由 websocket logout 钩子标记，异常残留由保留期清理任务回收。
    """
    from datetime import timedelta

    from common.core.config import SysConfig
    from identity.models import UserSession

    cutoff = timezone.now() - timedelta(seconds=SysConfig.SESSION_ONLINE_TIMEOUT)
    typed_value: int = UserSession.objects.filter(
        status=UserSession.Status.ONLINE, channel_name="", last_active__lt=cutoff
    ).update(status=UserSession.Status.OFFLINE)
    return typed_value


def clean_expired_sessions() -> int:
    """删除超过保留期（USER_SESSION_RETENTION_DAYS）的会话记录，分批删除，返回行数。"""
    from datetime import timedelta

    from common.core.config import SysConfig
    from identity.models import UserSession

    retention_days = SysConfig.USER_SESSION_RETENTION_DAYS
    if retention_days <= 0:
        return 0
    deadline = timezone.now() - timedelta(days=retention_days)
    removed = 0
    while True:
        pks = list(UserSession.objects.filter(last_active__lt=deadline).values_list("pk", flat=True)[:2000])
        if not pks:
            break
        removed += UserSession.objects.filter(pk__in=pks).delete()[0]
    return removed
