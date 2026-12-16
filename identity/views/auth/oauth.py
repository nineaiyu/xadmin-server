#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""第三方登录（OAuth2 / OIDC 通用 provider）：authorize / callback / 绑定管理。

**URL 白名单说明**：整段 `^/api/identity/auth/oauth/` 已在 `PERMISSION_WHITE_URL` 中，
因为登录前置的 authorize/callback 必须匿名可达；绑定管理是个人凭证（同 MFA/PAT 口径），
也不该依赖菜单权限。绑定端点使用项目统一权限类——其对白名单 URL 跳过菜单校验
（``_match_white_url`` 出口），同时保留 PAT scope 与应用四级授权校验（scope 限制的是
凭证本身，个人端点不应成为绕过面）。

**state 两种意图**（键空间隔离、一键一用）：登录 `issue_state` / 绑定 `issue_bind_state`；
回调先判绑定意图，命中即把 IdP 身份绑定到发起绑定的本人（不做登录）。
"""

from typing import Any

from django.contrib.auth import authenticate
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny

from audit.contracts import UserLoginLog
from common.core.permission import IsAuthenticated
from common.core.response import ApiResponse
from common.core.throttle import LoginThrottle
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from identity.models.oauth import UserOAuthBinding
from identity.serializers.oauth import OAuthBindingSerializer
from identity.serializers.userinfo import decrypt_submitted_password
from identity.services.auth_cookie import session_token_response
from identity.services.token_issue_login import issue_session_token
from identity.utils.oauth import (
    OAuthError,
    build_authorize_url,
    check_state_cookie,
    clear_state_cookie,
    consume_bind_state,
    consume_nonce,
    consume_state,
    exchange_code,
    fetch_userinfo,
    get_provider,
    get_providers,
    issue_bind_state,
    issue_nonce,
    issue_state,
    make_unique_username,
    mask_providers,
    peek_bind_state,
    resolve_subject,
    set_state_cookie,
)
from identity.utils.oidc import (
    fetch_oidc_identity,
    is_oidc_provider,
    prepare_oidc_provider,
    sync_group_roles,
)
from identity.views.auth.login import complete_login

logger = get_logger(__name__)

# 业务码：前端按码给出可读文案（不回显 IdP 原始报文）
OAUTH_ERROR_CODE = 1006


def _redirect_uri(request: Any, provider: str) -> str:
    """回调地址：固定落地页 + provider 标识（前端据此回传回调），
    避免被伪造的 redirect_uri 带走 code（换取 token 时用同一份地址校验）。
    """
    return f"{request.scheme}://{request.get_host()}/#/oauth/callback?provider={provider}"


def _fetch_identity(request: Any, provider: str, config: dict[str, Any], code: str, nonce: str | None = None) -> Any:
    """换码 + 取用户信息 + 解析 IdP 唯一标识（登录与绑定链路共用）。

    标准 OIDC：换码结果里的 ``id_token`` 经 JWKS 验签后取 claims（不再依赖
    userinfo 端点）；其余 flavor 行为不变。

    :return: ``(subject, userinfo)``；IdP 侧失败统一抛 `OAuthError`（可读文案）。
    """
    if is_oidc_provider(config):
        # 换码前解析 discovery 端点（token_url 可能只存在于 discovery 元数据里）
        prepare_oidc_provider(config)
        token_payload = exchange_code(config, code, _redirect_uri(request, provider))
        # authorize 阶段必下发 nonce：回调取不到（已消费/过期）即 fail-closed
        return fetch_oidc_identity(config, token_payload, nonce=nonce, require_nonce=True)
    token_payload = exchange_code(config, code, _redirect_uri(request, provider))
    # 传入完整 token payload：企微等 flavor 的身份标识在换码步即确定
    userinfo = fetch_userinfo(config, token_payload)
    return resolve_subject(config, userinfo), userinfo


def _authorize_url_with_nonce(request: Any, provider: str, config: dict[str, Any], state: str) -> str:
    """构造授权地址；OIDC 额外下发 nonce（回调校验 id_token 防重放）。"""
    if not is_oidc_provider(config):
        return build_authorize_url(config, _redirect_uri(request, provider), state)
    # discovery 可能失败（IdP 不可达）：此时直接返回可读错误，不把用户送到坏地址
    prepare_oidc_provider(config)
    return build_authorize_url(config, _redirect_uri(request, provider), state, nonce=issue_nonce(state))


def _profile_snapshot(userinfo: dict[str, Any]) -> dict[str, Any]:
    """绑定展示快照：只留昵称/邮箱/头像，IdP 原始报文不落库。"""
    return {
        "nickname": userinfo.get("nickname") or "",
        "email": userinfo.get("email") or "",
        "picture": userinfo.get("picture") or "",
    }


def _bind_identity(request: Any, provider: str, code: str, payload: dict[str, Any], state: str = "") -> Any:
    """绑定意图回调：把 IdP 身份绑定到**发起绑定的本人**（不登录、不签发 token）。

    归属校验（state 载荷 pk == 当前登录用户）放在最前：防止把别人的 IdP 身份
    绑到自己的账号，也防止把身份绑给他人——绑定唯一性由 (provider, subject) 约束兜底。
    """
    if payload.get("provider") != provider or not code:
        return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("The login link has expired, please try again"))
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or str(payload.get("user_pk")) != str(user.pk):
        return ApiResponse(
            code=OAUTH_ERROR_CODE,
            detail=_("The binding link does not belong to the current account, please login and retry"),
        )
    config = get_provider(provider, enabled_only=True)
    if not config:
        return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("Third-party login is not enabled"))
    try:
        subject, userinfo = _fetch_identity(request, provider, config, code, nonce=consume_nonce(state))
    except OAuthError as exc:
        return ApiResponse(code=OAUTH_ERROR_CODE, detail=exc.detail)

    existing = UserOAuthBinding.objects.filter(provider=provider, subject=subject).first()
    if existing and existing.user_id != user.pk:
        return ApiResponse(
            code=OAUTH_ERROR_CODE,
            detail=_("This third-party account is already bound to another account"),
        )
    if not existing:
        try:
            # savepoint 内建行：ATOMIC_REQUESTS 下裸 create 撞唯一约束会把请求事务
            # 标记为必须回滚，接口却按「已绑定」返回，导致整单静默回滚
            with transaction.atomic():
                UserOAuthBinding.objects.create(
                    user=user, provider=provider, subject=subject, profile=_profile_snapshot(userinfo)
                )
        except IntegrityError:
            # 并发下同一 IdP 身份重复绑定：唯一约束兜底，等价于幂等分支
            logger.info(f"oauth bind conflict tolerated. provider:{provider} user:{user.pk}")
    return ApiResponse(
        data={
            "bound": True,
            "already": bool(existing),
            "provider": provider,
            "provider_name": config.get("name") or provider,
            "subject": subject,
        }
    )


class OAuthProvidersAPIView(GenericAPIView):
    """可用第三方登录入口

    登录页可见的入口；未启用 / 未配置的不返回。
    """

    # 登录前置：必须匿名可达（项目默认权限类对匿名用户直接 401）
    permission_classes = [AllowAny]
    throttle_classes = [LoginThrottle]

    @extend_schema(responses=get_default_response_schema({"data": {"providers": [{"key": "str", "name": "str"}]}}))
    def get(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        providers = get_providers(enabled_only=True)
        # flavor 随下发（前端未来做品牌图标用，本期登录页仍按 name 渲染文本按钮）
        return ApiResponse(
            data={
                "providers": [
                    {"key": item["key"], "name": item["name"], "flavor": item.get("flavor", "oauth2")}
                    for item in mask_providers(providers)
                ]
            }
        )


class OAuthAuthorizeAPIView(GenericAPIView):
    """第三方登录授权跳转

    返回 IdP 授权地址（含一次性 state）。
    """

    # 登录前置：必须匿名可达（项目默认权限类对匿名用户直接 401）
    permission_classes = [AllowAny]
    throttle_classes = [LoginThrottle]

    @extend_schema(responses=get_default_response_schema({"data": {"url": "str", "state": "str"}}))
    def get(self, request: Any, provider: Any, *args: Any, **kwargs: Any) -> Any:
        config = get_provider(provider, enabled_only=True)
        if not config:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("Third-party login is not enabled"))
        state = issue_state(provider)
        try:
            url = _authorize_url_with_nonce(request, provider, config, state)
        except OAuthError as exc:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=exc.detail)
        response = ApiResponse(data={"url": url, "state": state})
        # 登录 state 与发起授权的浏览器会话绑定：回调时校验一致性，
        # 阻断「诱导受害者浏览器访问攻击者的 (code, state) 回调」登录 CSRF
        set_state_cookie(response, state, secure=request.is_secure())
        return response


class OAuthBindAuthorizeAPIView(GenericAPIView):
    """发起第三方账号绑定

    与登录 `authorize` 的唯一差别是 state 载荷（记录发起人 pk）：回调据此把 IdP 身份
    绑定到本人而不是登录换 token。跳转地址（redirect_uri）与登录一致，管理员无需额外配置。
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(responses=get_default_response_schema({"data": {"url": "str", "state": "str"}}))
    def get(self, request: Any, provider: Any, *args: Any, **kwargs: Any) -> Any:
        config = get_provider(provider, enabled_only=True)
        if not config:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("Third-party login is not enabled"))
        state = issue_bind_state(provider, request.user.pk)
        try:
            url = _authorize_url_with_nonce(request, provider, config, state)
        except OAuthError as exc:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=exc.detail)
        return ApiResponse(data={"url": url, "state": state})


class OAuthCallbackAPIView(GenericAPIView):
    """第三方登录回调

    state 命中绑定意图时只建立绑定（不登录换 token）；否则走登录链路，
    登录成功后**必须**走 `complete_login`（登录后置链路唯一入口），
    否则等于绕过登录 MFA / 会话登记 / 登录日志 / 锁定计数清理。
    """

    # 登录前置：必须匿名可达（项目默认权限类对匿名用户直接 401）
    permission_classes = [AllowAny]
    throttle_classes = [LoginThrottle]

    @extend_schema(responses=get_default_response_schema())
    def get(self, request: Any, provider: Any, *args: Any, **kwargs: Any) -> Any:
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        # 先判绑定意图：绑定 state 与登录 state 键空间隔离，互不通用。
        # 先只读校验登录态，通过后再消费 state——会话过期的用户重登后仍可重试
        bind_payload = peek_bind_state(state or "")
        if bind_payload is not None:
            user = getattr(request, "user", None)
            if not user or not user.is_authenticated or str(bind_payload.get("user_pk")) != str(user.pk):
                return ApiResponse(
                    code=OAUTH_ERROR_CODE,
                    detail=_("The binding link does not belong to the current account, please login and retry"),
                )
            bind_payload = consume_bind_state(state or "")
            if bind_payload is None:
                return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("The login link has expired, please try again"))
            return _bind_identity(request, provider, code, bind_payload, state or "")

        # 登录 CSRF 防护：state 必须由本浏览器会话的 authorize 下发（Cookie 一致）。
        # 不一致（含缺失）直接拒绝，且不消费 state（留待自然过期）。
        if not check_state_cookie(request, state):
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("The login link has expired, please try again"))

        bound_provider = consume_state(state or "")
        if not code or bound_provider != provider:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("The login link has expired, please try again"))
        config = get_provider(provider, enabled_only=True)
        if not config:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("Third-party login is not enabled"))

        try:
            subject, userinfo = _fetch_identity(request, provider, config, code, nonce=consume_nonce(state or ""))
        except OAuthError as exc:
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=exc.detail)

        binding = _existing_binding(provider, subject)

        if not binding:
            if not config.get("auto_create"):
                return ApiResponse(
                    code=OAUTH_ERROR_CODE,
                    detail=_("This account is not bound, please login and bind it first"),
                )
            binding = _create_user_and_binding(provider, config, subject, userinfo)

        user = binding.user
        # binding.user 走关系取值（不过软删管理器）：回收站账号的 is_active 仍为 True，
        # 必须显式判 deleted_at——否则删号后仍能走完登录链路并签发会话
        if not user.is_active or getattr(user, "deleted_at", None):
            return ApiResponse(code=OAUTH_ERROR_CODE, detail=_("The account has been disabled"))

        # OIDC 组 → 角色同步：本地角色以本次登录 claims 为准，
        # 必须在 complete_login 之前（权限判定读取的是库内角色）
        if is_oidc_provider(config):
            sync_group_roles(user, config, userinfo)

        mfa_response = complete_login(request, user, login_type=UserLoginLog.LoginTypeChoices.OAUTH)
        if mfa_response:
            # state 已校验消费完毕，清理会话绑定 Cookie
            clear_state_cookie(mfa_response)
            return mfa_response

        # 会话登记 + sid claim + 生命周期 + 改密标记 + last_login（与本地登录同口径）
        result = issue_session_token(request, user, UserLoginLog.LoginTypeChoices.OAUTH)
        response = session_token_response(request, result)
        clear_state_cookie(response)
        return response


class OAuthBindingsAPIView(GenericAPIView):
    """本人第三方绑定列表（归属个人，不提供他人查询）。"""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses=get_default_response_schema())
    def get(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        rows = UserOAuthBinding.objects.filter(user=request.user).select_related("user")
        names = {item["key"]: item["name"] for item in get_providers()}
        data = [
            {
                **OAuthBindingSerializer(row).data,
                "provider_name": names.get(row.provider, row.provider),
            }
            for row in rows
        ]
        return ApiResponse(data=data)


class OAuthUnbindAPIView(GenericAPIView):
    """解绑第三方账号

    口令二次确认 + 禁止解掉最后一种登录方式（防自锁）。
    """

    permission_classes = [IsAuthenticated]

    class UnbindSerializer(serializers.Serializer):
        password = serializers.CharField(required=True, write_only=True, label=_("Password"))

    @extend_schema(request=UnbindSerializer, responses=get_default_response_schema())
    def delete(self, request: Any, pk: Any, *args: Any, **kwargs: Any) -> Any:
        # 路由 pk 段是自由字符串：非数字直接落进 filter(pk=...) 会让 ORM 抛 ValueError（500），
        # 畸形主键与「绑定不存在」同口径返回
        try:
            binding_pk = int(str(pk))
        except (TypeError, ValueError):
            return ApiResponse(code=1001, detail=_("The binding does not exist"))
        binding = UserOAuthBinding.objects.filter(pk=binding_pk, user=request.user).first()
        if not binding:
            return ApiResponse(code=1001, detail=_("The binding does not exist"))
        serializer = self.UnbindSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # 与改密/口令核验同口径：前端提交 AESCipherV2(username) 密文；关闭加密开关时
        # 解密失败回退明文，兼容旧客户端与脚本调用。
        password = decrypt_submitted_password(
            request.user, serializer.validated_data["password"], field="password", log_prefix="oauth unbind"
        )
        if not authenticate(username=request.user.username, password=password):
            return ApiResponse(code=1001, detail=_("Incorrect password"))
        if not UserOAuthBinding.user_has_other_login_method(request.user, exclude_pk=binding.pk):
            return ApiResponse(
                code=OAUTH_ERROR_CODE,
                detail=_("This is the only login method, bind another one before unbinding"),
            )
        binding.delete()
        return ApiResponse(detail=str(_("Unbound successfully")))


def _existing_binding(provider: Any, subject: Any) -> Any:
    """按 ``(provider, subject)`` 回查既有绑定（登录 / 建号冲突的同一收敛点）。"""
    return UserOAuthBinding.objects.filter(provider=provider, subject=subject).select_related("user").first()


def _create_user_with_binding(provider: Any, subject: Any, userinfo: Any) -> Any:
    """按 `provider_subject` 规则建号并绑定（密码置为不可用，防本地口令爆破）。"""
    from identity.models import UserInfo

    username = make_unique_username(provider, subject)
    user = UserInfo(username=username, nickname=str(userinfo.get("nickname") or username))
    email = str(userinfo.get("email") or "")
    # 邮箱是登录标识（库层非空唯一）：IdP 返回的邮箱已被本地账号占用时不阻断建号，
    # 与 LDAP 首登同口径丢弃邮箱，避免唯一冲突导致首次登录 500。
    user.email = email if email and not UserInfo.objects.filter(email=email).exists() else ""
    user.set_unusable_password()
    user.save()
    return UserOAuthBinding.objects.create(
        user=user,
        provider=provider,
        subject=subject,
        profile=_profile_snapshot(userinfo),
    )


def _create_user_and_binding(provider: Any, config: Any, subject: Any, userinfo: Any) -> Any:
    """auto_create：按 `provider_subject` 规则建号并绑定（密码置为不可用，防本地口令爆破）。

    并发首登（同一 IdP 身份同时回调两个请求）会在 ``(provider, subject)`` 唯一约束上
    冲突：捕获后回查对手已提交的绑定继续登录，不让用户看到 500。
    """
    existing = _existing_binding(provider, subject)
    if existing is not None:
        return existing
    try:
        # savepoint 内建行：ATOMIC_REQUESTS 下裸 create 撞唯一约束会把请求事务
        # 标记为必须回滚，连既有绑定的回查也会失败
        with transaction.atomic():
            return _create_user_with_binding(provider, subject, userinfo)
    except IntegrityError:
        existing = _existing_binding(provider, subject)
        if existing is None:
            # 非 (provider, subject) 冲突（如用户名截断撞车）：不是并发首登，照旧上抛
            raise
        logger.info(f"oauth auto create conflict tolerated. provider:{provider} user:{existing.user_id}")
        return existing
