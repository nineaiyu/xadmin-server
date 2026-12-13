#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : user_invite
"""邀请开户：邀请令牌 + 邮件 + 激活设置密码。

流程：

1. 管理端 ``POST /api/identity/user/{pk}/invite``（权限点 ``invite:SystemUser``）→
   :func:`send_invite`：置 ``invite_status=pending`` + 密码置为不可用（登录被拒）+
   生成一次性令牌（``TokenTempCache``，``scene=user_invite``，TTL 72 小时）+ 发邀请邮件；
2. 激活页 ``POST /api/identity/auth/invite/accept``（匿名）：校验令牌 → 密码强度 / 泄露库 /
   历史校验（与注册、忘记密码重置同口径）→ ``set_password`` + ``invite_status=accepted``
   + ``record_password_hash``（顺带清除强制改密标记、刷新密码过期计时）；
3. 令牌一次性（激活即失效）；无效 / 过期 / 已激活返回可读文案，不泄露具体原因。

安全与边界：

- 未配置邮件渠道时 :func:`mail_channel_configured` 返回 False，调用方 fail-closed 返回
  可读错误，避免「以为发了邀请实际没发」；
- **重发邀请会把已激活账号重新置为待激活**（密码立即失效），前端需二次确认；
- 邀请账号采用「不可用密码」而非 ``is_active=False``：登录被拒的同时不与「停用」语义混淆
  （安全巡检 / 到期停用任务的 `is_active` 口径不受影响）。
"""

from typing import Any

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from common.core.config import SysConfig
from common.utils import get_logger

logger = get_logger(__name__)

INVITE_SCENE = "user_invite"
INVITE_TOKEN_TTL = 72 * 3600  # 72 小时
INVITE_INVALID_MESSAGE = _("Invitation link is invalid or has expired")
INVITE_ACCEPTED_MESSAGE = _("Account already activated, please sign in directly")
INVITE_MAIL_UNAVAILABLE_MESSAGE = _("Mail channel is not configured, unable to send invitation")


def mail_channel_configured() -> bool:
    """邮件渠道是否可用：locmem/console 后端视为可用（开发 / 测试态）。"""
    backend = str(getattr(settings, "EMAIL_BACKEND", "") or "")
    if "locmem" in backend or "console" in backend:
        return True
    return bool(getattr(settings, "EMAIL_HOST", ""))


def invite_requested(data: Any) -> bool:
    """请求体中的「创建即邀请」开关：JSON 布尔与表单字符串均兼容。"""
    if data is None or not hasattr(data, "get"):
        return False
    value = data.get("invite")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def generate_invite_token(user: Any) -> str:
    from common.utils.verify_code import TokenTempCache

    typed_value: str = TokenTempCache.generate_cache_token(
        INVITE_TOKEN_TTL, {"scene": INVITE_SCENE, "user_id": user.pk}
    )
    return typed_value


def resolve_invite_token(token: Any) -> Any:
    """校验邀请令牌：返回 ``(user, state)``，state ∈ ``invalid / accepted / pending``。"""
    from common.utils.verify_code import TokenTempCache

    data = TokenTempCache.validate_cache_token(token) if token else None
    if not isinstance(data, dict) or data.get("scene") != INVITE_SCENE:
        return None, "invalid"
    from identity.models import UserInfo

    user = UserInfo.objects.filter(pk=data.get("user_id")).first()
    if user is None:
        return None, "invalid"
    if user.invite_status != UserInfo.InviteStatusChoices.PENDING:
        TokenTempCache.expired_cache_token(token)
        return user, "accepted"
    return user, "pending"


def invite_link(token: str, request: Any = None) -> str:
    base = str(getattr(SysConfig, "WEB_SITE_URL", "") or "").strip()
    if not base and request is not None:
        # 未配置站点地址时按请求 Host 推导：只有通过 Django ALLOWED_HOSTS 校验的 Host
        # 才可用于邀请链接（伪造 Host 头不能成为邮件里的钓鱼链接基址）
        try:
            request.get_host()
        except DisallowedHost as exc:
            raise ValidationError(
                _("WEB_SITE_URL is not configured and the request host is not an allowed host; configure WEB_SITE_URL")
            ) from exc
        base = request.build_absolute_uri("/")
    if not base:
        base = "http://127.0.0.1:8848/"
    return f"{base.rstrip('/')}/#/invite/accept?token={token}"


def send_invite(user: Any, request: Any = None) -> str:
    """发送（或重发）邀请：置待激活 + 密码不可用 + 邮件链接；返回一次性令牌。"""
    from identity.models import UserInfo

    # fail-closed：没有投递通道或收件邮箱时不能把账号置为待激活（否则用户既收不到
    # 邀请也无法用密码登录，管理端却看到成功）。
    if not mail_channel_configured():
        raise ValidationError(INVITE_MAIL_UNAVAILABLE_MESSAGE)
    if not str(getattr(user, "email", "") or "").strip():
        raise ValidationError(_("The user has no email address; add one before inviting"))

    token = generate_invite_token(user)
    # 链接基址校验先于落库：Host 不合法时不能把账号置为待激活（否则用户收不到邀请也无法登录）
    link = invite_link(token, request)
    user.invite_status = UserInfo.InviteStatusChoices.PENDING
    user.invited_time = timezone.now()
    user.set_unusable_password()
    user.save(update_fields=["invite_status", "invited_time", "password"])

    title = _("Account activation invitation")
    message = _(
        "You are invited to activate your account (%(username)s). "
        "Please open the link within 72 hours to set your password: %(link)s"
    ) % {"username": user.username, "link": link}
    try:
        from common.tasks import send_mail_async

        send_mail_async.delay(str(title), str(message), [user.email], html_message=str(message))
    except Exception:  # noqa: BLE001 邮件队列异常不阻断邀请创建
        logger.warning("send invite mail failed. user: %s", user, exc_info=True)
    logger.info("invite user %s (pending)", user.username)
    return token


def accept_invite(user: Any, password: str) -> Any:
    """设置密码并完成激活；返回 ``(ok, detail)``。"""
    from identity.models import UserInfo
    from identity.serializers.user import ensure_local_password_changeable
    from settings.utils.password import (
        check_history_password,
        check_leak_password,
        check_password_rules,
        record_password_hash,
    )

    try:
        ensure_local_password_changeable(user)
    except Exception as exc:  # noqa: BLE001 统一转 (ok, detail) 契约
        detail = getattr(exc, "detail", None)
        return False, str(detail[0] if isinstance(detail, list) and detail else detail or exc)
    if not check_password_rules(password, user.is_superuser):
        return False, str(_("Password does not match security rules"))
    if check_leak_password(password):
        return False, str(_("Password has been leaked, please change to another one"))
    if check_history_password(user, password):
        return False, str(
            _("Password cannot reuse the recent %(count)s passwords")
            % {"count": settings.SECURITY_PASSWORD_HISTORY_COUNT}
        )
    user.set_password(password)
    user.invite_status = UserInfo.InviteStatusChoices.ACCEPTED
    user.save(update_fields=["password", "invite_status"])
    record_password_hash(user, user.password)
    from identity.utils.session import revoke_user_credentials

    revoke_user_credentials(user.pk, operator=user)
    logger.info("activate invited user %s", user.username)
    return True, str(_("Activated successfully, please sign in"))
