#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : system
# author : ly_13
# date : 6/2/2023
import functools
import hashlib
import secrets
from typing import Any, cast
from urllib.parse import urlsplit

from django.http.cookie import parse_cookie
from django.utils.translation import gettext_lazy as _
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, NotAuthenticated, PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from common.cache.storage import BlackAccessTokenCache, SessionTokenRevokedCache, UserTokenRevokedCache
from common.contracts import emit_webhook_event, publish_api_quota_warning
from common.settings_contract import kernel_required_setting, kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)


def read_auth_cookie(request: Any, name: str) -> str:
    """认证 Cookie 的**单一读取入口**（HTTP_COOKIE → parse_cookie → 值）。

    所有取认证凭证 Cookie 的位置（access 的 X-Token 回退、refresh 的
    X-Refresh-Token 双读、未来的新 Cookie 面）必须经本函数，不得各写一份
    ``request.META.get("HTTP_COOKIE")`` + ``parse_cookie``——分散解析会在
    HttpOnly 双模式（AUTH_COOKIE_HTTPONLY）演进时出现口径分叉（如大小写、
    多值、缺键归一）。守护测试 ``tests/unit/common/test_auth_cookie_entry.py``
    静态扫描全仓 ``parse_cookie`` / ``HTTP_COOKIE`` 直读点，绕开本入口即红。
    """
    cookies = request.META.get("HTTP_COOKIE")
    if not cookies:
        return ""
    return str(parse_cookie(cookies).get(name) or "")


def auth_required(view_func: Any) -> Any:
    @functools.wraps(view_func)
    def wrapper(view: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        if request.user and request.user.is_authenticated:
            return view_func(view, request, *args, **kwargs)
        raise NotAuthenticated(_("Unauthorized authentication"))

    return wrapper


# IP 白名单未命中的告警节流窗口（秒）：防伪造请求刷日志
PAT_IP_REJECT_LOG_THROTTLE_SECONDS = 60


def _log_pat_ip_rejection(pat: Any, client_ip: Any) -> None:
    """IP 白名单未命中告警（按凭证节流；缓存不可用时退化为每次都记，不静默）。"""
    from django.core.cache import cache

    try:
        first = cache.add(f"pat_ip_rejected_{pat.pk}", 1, PAT_IP_REJECT_LOG_THROTTLE_SECONDS)
    except Exception:  # noqa: BLE001 缓存不可用时仍需留痕
        first = True
    if first:
        logger.warning("pat ip not allowed. token:%s ip:%s", pat.token_prefix, client_ip)


def hash_pat_token(raw_token: str) -> str:
    """PAT 明文凭证的存储哈希（sha256）。

    独立成模块级函数：认证类、权限类与序列化器都要用，避免「类内静态方法 +
    循环依赖只能在文件底部 import」的写法。
    """
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


#: 个人访问令牌前缀（认证链的历史口径，``Authorization: Pat <token>``）
PAT_TOKEN_PREFIX = "pat"


def new_token_secret(prefix: str = PAT_TOKEN_PREFIX) -> tuple[str, str, str]:
    """生成 (明文 token, 落库哈希, 展示前缀) 三元组。

    个人访问令牌属内核身份能力（不随开放平台包摘除）：明文 = 前缀 + 32 字节 URL 安全
    随机串（历史口径）；哈希 = sha256（:func:`hash_pat_token`，认证链同口径）；展示前缀
    = 明文前 12 字符（列表页脱敏展示）。开放平台应用 / OAuth 凭证沿用同一签发口径。
    """
    raw_token = f"{prefix}_{secrets.token_urlsafe(32)}"
    return raw_token, hash_pat_token(raw_token), raw_token[:12]


def check_api_application_quota(application: Any) -> None:
    """每日配额计数 + 告警，``daily_quota_hard`` 开启时超限硬阻断（429）。

    计数键按「应用 + 自然日」（TTL 两天，跨日自然滚动）；达到
    ``quota_alert_percent`` 阈值当日首次越线时发一次告警（站内信给超管 +
    webhook 事件 ``api_quota.warning``）。默认软口径不拒绝请求；应用开启
    ``daily_quota_hard`` 后**超过** ``daily_quota`` 的请求抛 429——对外承诺的
    「每日 X 次」由此可被真正执行（否则只有每分钟硬限，日配额形同观测项）。
    """
    quota = application.daily_quota or 0
    if quota <= 0:
        return
    from django.core.cache import cache
    from django.utils import timezone

    day = timezone.now().strftime("%Y%m%d")
    count_key = f"api_app_quota_{application.pk}_{day}"
    try:
        if cache.add(count_key, 1, 60 * 60 * 48):
            count = 1
        else:
            count = cache.incr(count_key)
    except ValueError:  # 窗口刚过期被清理：按首次计数处理
        cache.add(count_key, 1, 60 * 60 * 48)
        count = 1
    if count > quota and application.daily_quota_hard:
        from common.core.response.exception import ReadableThrottled

        logger.warning(
            "api application daily quota exceeded. app:%s client_id:%s used:%s quota:%s",
            application.pk,
            application.client_id,
            count,
            quota,
        )
        raise ReadableThrottled(detail=_("Daily quota exceeded for this application"))
    threshold = max(1, int(quota * (application.quota_alert_percent or 80) / 100))
    if count < threshold:
        return
    warn_key = f"api_app_quota_warn_{application.pk}_{day}"
    try:
        if not cache.add(warn_key, 1, 60 * 60 * 48):
            return  # 当日已告警
    except Exception:  # noqa: BLE001 缓存故障按已告警处理（不重复打扰）
        return
    notify_api_quota_warning(application, count, quota)


def notify_api_quota_warning(application: Any, used: int, quota: int) -> None:
    """配额软告警：站内信（超管）+ webhook 事件；任何故障只记日志。"""
    info = {
        "application": application.name,
        "client_id": application.client_id,
        "used": used,
        "quota": quota,
    }
    try:
        publish_api_quota_warning(info)
    except Exception:  # noqa: BLE001
        logger.warning("send api quota warning message failed", exc_info=True)
    try:
        emit_webhook_event("api_quota.warning", info)
    except Exception:  # noqa: BLE001
        logger.warning("emit api quota warning event failed", exc_info=True)


def check_api_application_rate_limit(application: Any) -> None:
    """开放平台应用限流：按应用 + 分钟窗口计数，超限抛 429；0 = 不限。

    在认证成功处生效：应用凭证的每一次已认证请求都计数（含 4xx 业务响应，
    与「按应用配额」语义一致），窗口键带分钟编号自然滚动、无需清理。
    """
    limit = application.rate_limit_per_minute or 0
    if limit <= 0:
        return
    from django.core.cache import cache
    from django.utils import timezone

    from common.core.response.exception import ReadableThrottled

    window = int(timezone.now().timestamp() // 60)
    key = f"api_app_rate_{application.pk}_{window}"
    if cache.add(key, 1, 60):
        return
    try:
        count = cache.incr(key)
    except ValueError:  # 窗口刚过期被清理：按首次计数处理
        cache.add(key, 1, 60)
        count = 1
    if count > limit:
        # 可读文案：调用方需区分「等下一分钟」与「等次日配额重置」
        raise ReadableThrottled(detail=_("Rate limit exceeded for this application"))


def enforce_cookie_csrf(request: Any) -> None:
    """Cookie 通道非安全方法的 CSRF 服务端兜底（Bearer / PAT 头凭证不经此路径）。

    Cookie 是浏览器自动携带的环境凭证，前端仅靠 SameSite 收敛不够（Cookie 回退
    认证使跨站表单 / 脚本可借登录态发起写请求）。规则：

    - 带 ``Origin`` 且不可信 → 拒绝；无 Origin 但带 ``Referer`` 时按其源判定；
    - 两者都缺失时按 ``CSRF_REQUIRE_ORIGIN``（默认放行，保持 CLI / 脚本
      直调无浏览器头的兼容口径）。

    独立为模块级函数：认证类之外还有「凭证经 Cookie 而非认证链」的端点
    （如刷新端点读 X-Refresh-Token Cookie），必须复用同一判定，不得另写一套。
    """
    if str(request.method or "").upper() in CookieJWTAuthentication.CSRF_SAFE_METHODS:
        return
    origin = str(request.META.get("HTTP_ORIGIN") or "").strip()
    referer = str(request.META.get("HTTP_REFERER") or "").strip()
    if not origin and not referer:
        if kernel_setting("CSRF_REQUIRE_ORIGIN"):
            raise PermissionDenied(_("Cross-site request rejected: Origin header is required"))
        return
    if origin:
        source = origin
    else:
        parsed = urlsplit(referer)
        source = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    if source and CookieJWTAuthentication._origin_allowed(request, source):
        return
    logger.warning(
        "cookie auth csrf rejected. path:%s origin:%s referer:%s",
        getattr(request, "path", ""),
        origin,
        referer,
    )
    raise PermissionDenied(_("Cross-site request rejected: the request origin is not allowed"))


class ServerAccessToken(AccessToken):
    """
    自定义的token方法是为了登出的时候，将 access token 禁用
    """

    @staticmethod
    def _revocation_values(cache: Any, keys: list[str]) -> dict[str, Any]:
        """吊销状态读取：缓存故障必须 fail-closed（拒绝令牌），不能当作「未吊销」。

        默认 CACHES 开启 IGNORE_EXCEPTIONS（Redis 故障时读返回 None/空）——
        黑名单/强制下线/单会话撤销三处判断若走降级读，故障窗口内已登出或被踢的
        access token 会全部复活。这里绕过降级包装直接读客户端，异常即拒绝。
        """
        client = getattr(cache, "client", None)
        if client is not None and hasattr(client, "get_many"):
            try:
                return cast(dict[str, Any], client.get_many(keys))
            except Exception as exc:  # noqa: BLE001 Redis 不可用：吊销状态未知按已吊销处理
                logger.warning("token revocation cache unavailable, fail closed", exc_info=True)
                raise TokenError(_("Token is invalid or expired")) from exc
        return cast(dict[str, Any], cache.get_many(keys))

    def verify(self) -> None:
        # 认证热路径：黑名单 / 用户级失效 / 会话级失效三处键值一次 get_many 取回
        # （原先三次独立 GET = 每个已认证请求 3 次 Redis 往返，合并后 1 次；
        # django-redis 下 get_many 走单次管线，语义与逐个 cache.get 完全一致）
        from django.core.cache import cache

        user_id = self.payload.get("user_id")
        # token 在认证链路为 bytes，兼容 str 入参（测试/工具直调）
        raw_token = self.token if isinstance(self.token, bytes) else str(self.token).encode()
        sid = self.payload.get("sid")
        # 黑名单键派生用 MD5 仅作定长缓存键（非安全用途，usedforsecurity=False
        # 显式声明并消解扫描器误报）；改算法会让存量黑名单键失配，故保持算法
        black_key = BlackAccessTokenCache(user_id, hashlib.md5(raw_token, usedforsecurity=False).hexdigest()).cache_key
        revoked_key = UserTokenRevokedCache(user_id).cache_key
        session_key = SessionTokenRevokedCache(sid).cache_key if sid else None
        keys = [black_key, revoked_key] + ([session_key] if session_key else [])
        values = self._revocation_values(cache, keys)

        if values.get(black_key):
            raise TokenError(_("Token is invalid or expired"))
        # 强制下线（踢全部会话）：服务端拿不到用户的 token 清单，用「失效时间戳 +
        # iat 比较」拒绝被踢时刻之前签发的所有 access token
        revoked_at = values.get(revoked_key)
        if revoked_at and float(self.payload.get("iat", 0)) <= float(revoked_at):
            raise TokenError(_("Token is invalid or expired"))
        # 单会话下线（在线用户页行维度）：按登录时写入的 sid claim 精确拒绝，
        # 不影响该用户其他在用登录；旧 token 无 sid 自然跳过
        if session_key and values.get(session_key):
            raise TokenError(_("Token is invalid or expired"))
        super().verify()


class GetUserFromAccessToken(AccessToken):
    token_type = "refresh"


class CookieJWTAuthentication(JWTAuthentication):
    """
    支持cookie认证，是为了可以访问 django-proxy 的页面，比如 flower
    """

    #: 免 CSRF 兜底校验的安全方法（与 Django CsrfViewMiddleware 口径一致：
    #: GET / HEAD / OPTIONS / TRACE 之外的方法一律校验）
    CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

    #: access token 的 Cookie 名（与前端 TokenKey 一致；双模式同名单签发，
    #: 开关切换时服务端 Cookie 原位覆写旧 JS Cookie）
    AUTH_ACCESS_COOKIE_NAME = "X-Token"

    def get_header(self, request: Any) -> Any:
        header = super().get_header(request)
        if not header:
            token = read_auth_cookie(request, self.AUTH_ACCESS_COOKIE_NAME)
            if token:
                header = f"Bearer {token}".encode()
        return header

    def _credentials_from_cookie(self, request: Any) -> bool:
        """凭证是否走 X-Token Cookie 通道（Authorization 头缺席时才可能）。"""
        if JWTAuthentication.get_header(self, request):
            return False
        return bool(read_auth_cookie(request, self.AUTH_ACCESS_COOKIE_NAME))

    @staticmethod
    def _origin_allowed(request: Any, origin: str) -> bool:
        """Origin / Referer 源是否可信：同源 或 ``CSRF_TRUSTED_ORIGINS`` 白名单。

        - 同源按 ``host[:port]`` 收敛比较（不比 scheme）：TLS 终结于反向代理时
          ``request.is_secure()`` 依赖 ``SECURE_PROXY_SSL_HEADER`` 转发头，参与
          scheme 比较会在未配置该头的既有部署上把合法同源请求误拒；Origin 的
          host 部分不受请求方控制，host 一致即视为同源；
        - 白名单口径与 Django CsrfViewMiddleware 一致：无通配条目按完整源精确
          匹配，``https://*.example.com`` 形态按「同 scheme + 子域」放行。
        """
        from django.utils.http import is_same_domain

        parsed = urlsplit(str(origin))
        if not parsed.netloc:
            return False
        try:
            if parsed.netloc.lower() == str(request.get_host()).lower():
                return True
        except Exception:  # noqa: BLE001 DisallowedHost 等：按不可信处理
            pass
        # framework 键（global_settings 恒有值）：宿主未显式配置时按 Django 全局缺省 [] 工作
        for entry in kernel_required_setting("CSRF_TRUSTED_ORIGINS") or []:
            text = str(entry)
            if "*" not in text:
                if text.lower() == str(origin).lower():
                    return True
                continue
            entry_parsed = urlsplit(text)
            if entry_parsed.scheme and entry_parsed.scheme != parsed.scheme:
                continue
            if is_same_domain(parsed.netloc, entry_parsed.netloc.lstrip("*")):
                return True
        return False

    def _enforce_cookie_csrf(self, request: Any) -> None:
        """Cookie 通道非安全方法的 CSRF 兜底（实现统一走模块级 enforce_cookie_csrf）。"""
        enforce_cookie_csrf(request)

    def authenticate(self, request: Any) -> Any:
        # Cookie 通道先过 CSRF 兜底再验 token：Bearer / PAT 头凭证不经此分支
        if self._credentials_from_cookie(request):
            self._enforce_cookie_csrf(request)
        result = super().authenticate(request)
        if result:
            # 会话活跃刷新（登录即登记的 UserSession）：节流门控在 touch 内部，
            # 失败静默——会话管理属附加能力，不能影响认证主链路
            try:
                sid = result[1].payload.get("sid")
                if sid:
                    from django.apps import apps

                    apps.get_model("identity", "UserSession").touch(sid)
            except Exception:  # noqa: BLE001 会话刷新失败不影响认证
                pass
        return result


class PersonalAccessTokenAuthentication(BaseAuthentication):
    """个人访问令牌（PAT）认证：`Authorization: Pat <token>`。

    - 与 JWT 认证链并列（DEFAULT_AUTHENTICATION_CLASSES 末位）：无 PAT 头时静默
      返回 None，完全不影响既有认证方式；带了 PAT 头但无效则显式 401（fail-closed）。
    - PAT 完全继承所属用户（creator）既有权限：三层权限/数据权限/审计全链路天然生效，
      不能越过用户权限。
    - 不建 UserSession、不受 UserTokenRevokedCache 影响（按 iat 只针对 JWT）；
      吊销 = 置 is_active=False，每次认证查库即时生效。
    - last_used_time 经 Redis 60s 节流更新，防止高频机器请求刷库。
    """

    keyword = "pat"
    LAST_USED_THROTTLE_SECONDS = 60

    @staticmethod
    def hash_token(raw_token: str) -> str:
        # 保留类方法入口（既有调用点/测试引用），实现统一走 hash_pat_token
        return hash_pat_token(raw_token)

    def authenticate(self, request: Any) -> Any:
        header = request.META.get("HTTP_AUTHORIZATION", "")
        if not header:
            return None
        parts = header.split()
        if len(parts) != 2 or parts[0].lower() != self.keyword:
            return None

        from django.apps import apps
        from django.core.cache import cache
        from django.utils import timezone

        # 惰性 import：common.utils.request 顶层反向依赖本模块的 token 类
        from common.utils.request import get_request_ip

        token_model = apps.get_model("identity", "PersonalAccessToken")
        pat = (
            token_model.objects.filter(token_hash=self.hash_token(parts[1]), is_active=True)
            .select_related("creator", "api_application")
            .first()
        )
        if pat is None:
            raise AuthenticationFailed(_("Token is invalid or expired"))
        now = timezone.now()
        if pat.expired_at and pat.expired_at <= now:
            raise AuthenticationFailed(_("Token is invalid or expired"))
        user = pat.creator
        # 软删用户的机器凭证必须失效：pat.creator 走关系取值，不经过 UserInfo 的
        # 软删管理器（离职/违规账号软删后 PAT 仍可用的历史缺口）
        if user is None or not user.is_active or getattr(user, "deleted_at", None):
            raise AuthenticationFailed(_("User account is disabled"))

        client_ip = get_request_ip(request)
        if not ip_allowed_by_allowlist(client_ip, pat.ip_allowlist):
            # 拒绝前埋点：认证失败会清空 request.auth，中间件据此把本次被拒请求
            # 归集到该凭证（审计可回溯「哪个凭证从哪被拒」）
            try:
                request._pat_rejected_token_pk = pat.pk
            except AttributeError:
                pass
            _log_pat_ip_rejection(pat, client_ip)
            raise AuthenticationFailed(_("Token is not allowed from this IP address"))

        # scope 清单挂 request（消费方 = 认证后的统一权限层 PatScopePermission）：
        # 认证类内不做拒绝——双 header（JWT 优先）时本类不会被调用，拒绝逻辑必须下沉
        # 开放平台应用：应用停用/过期即凭证失效（与凭证自身状态解耦，即时生效），
        # 并通过后按应用维度限流（超限 429，凭证仍有效）
        if pat.api_application is not None:
            application = pat.api_application
            if not application.is_active or (application.expired_at and application.expired_at <= now):
                raise AuthenticationFailed(_("Token is invalid or expired"))
            check_api_application_rate_limit(application)
            # 每日配额计数与告警；应用开启 daily_quota_hard 时超限 429
            check_api_application_quota(application)

        request.pat_scopes = pat.scopes or []

        # last_used_time 节流更新：cache.add 原子占位，60s 内多次请求只回写一次
        throttle_key = f"pat_last_used_{pat.pk}"
        if cache.add(throttle_key, 1, self.LAST_USED_THROTTLE_SECONDS):
            token_model.objects.filter(pk=pat.pk).update(last_used_time=now)
        return (user, pat)


from common.core.auth.auth_scopes import (  # noqa: F401  (实现拆至 auth_scopes，此处再导出保持调用面；逐名 as 形式=显式再导出)
    SCOPE_HTTP_METHODS as SCOPE_HTTP_METHODS,
)
from common.core.auth.auth_scopes import (
    SCOPE_METHOD_RE as SCOPE_METHOD_RE,
)
from common.core.auth.auth_scopes import (
    _compiled_scope_matcher as _compiled_scope_matcher,
)
from common.core.auth.auth_scopes import (
    _normalize_scope_path as _normalize_scope_path,
)
from common.core.auth.auth_scopes import (
    ip_allowed_by_allowlist as ip_allowed_by_allowlist,
)
from common.core.auth.auth_scopes import (
    normalize_scope_entry as normalize_scope_entry,
)
from common.core.auth.auth_scopes import (
    path_allowed_by_scopes as path_allowed_by_scopes,
)
from common.core.auth.auth_scopes import (
    split_scope_entry as split_scope_entry,
)
