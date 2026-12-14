# -*- coding: utf-8 -*-
"""身份联邦：登录后置链路单一入口 / state 一次性 / 绑定与自动建号 / 解绑自锁防护。

**回归重点**：任何登录路径都必须走 `complete_login`，否则等于绕过登录 MFA、
不登记会话、不写登录日志、不清锁定计数。这里用参数化把「新路径漏接 MFA」钉死。
"""

import pytest
from django.core.cache import cache
from rest_framework.test import APIRequestFactory, force_authenticate

from audit.models.log import UserLoginLog
from common.base.crypto import AESCipherV2
from identity.models.oauth import UserOAuthBinding
from identity.services.auth_login import complete_login
from identity.utils.oauth import (
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL,
    OAuthError,
    build_authorize_url,
    consume_bind_state,
    consume_state,
    issue_bind_state,
    issue_state,
    make_unique_username,
    validate_providers,
)
from identity.views.auth.oauth import (
    OAUTH_ERROR_CODE,
    OAuthBindAuthorizeAPIView,
    OAuthBindingsAPIView,
    OAuthCallbackAPIView,
    OAuthProvidersAPIView,
    OAuthUnbindAPIView,
)

pytestmark = pytest.mark.django_db

PROVIDER_KEY = "stub-idp"
PROVIDER = {
    "key": PROVIDER_KEY,
    "name": "Stub IdP",
    "enabled": True,
    "client_id": "client-1",
    "client_secret": "secret-1",
    "authorize_url": "https://idp.example.com/authorize",
    "token_url": "https://idp.example.com/token",
    "userinfo_url": "https://idp.example.com/userinfo",
    "scope": "openid profile email",
    "subject_field": "sub",
    "auto_create": False,
}


@pytest.fixture
def oauth_config(settings):
    """写入 provider 配置（绕过种子：直接塞 SysConfig 可见的配置行）。"""
    from common.core.config import SysConfig
    from system.models import SystemConfig

    SystemConfig.objects.update_or_create(
        key="OAUTH_PROVIDERS", defaults={"value": [dict(PROVIDER)], "is_active": True}
    )
    cache.clear()
    yield SysConfig
    SystemConfig.objects.filter(key="OAUTH_PROVIDERS").delete()
    cache.clear()


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeClient:
    """可注入的 http 客户端：让 token/userinfo 交换完全离线可测。"""

    def __init__(self, token_payload=None, userinfo=None, error=False):
        self.token_payload = token_payload or {"access_token": "token-1"}
        self.userinfo = userinfo or {"sub": "subject-1", "nickname": "Nick"}
        self.error = error

    def post(self, url, data=None, timeout=None):
        if self.error:
            raise RuntimeError("network down")
        return FakeResponse(self.token_payload)

    def get(self, url, headers=None, timeout=None):
        if self.error:
            raise RuntimeError("network down")
        return FakeResponse(self.userinfo)


@pytest.fixture
def stub_idp(monkeypatch):
    """把 oauth 工具里的默认 http 客户端换成 stub。"""
    holder = {}

    def install(client):
        holder["client"] = client
        # 出站缝已统一到 `_pinned_request`（守卫校验 + 固定解析连接）：替换该缝
        # 即让 token/userinfo 交换完全离线可测
        monkeypatch.setattr(
            "identity.utils.oauth._pinned_request",
            lambda method, url, **kwargs: getattr(holder["client"], method.lower())(url, **kwargs),
            raising=True,
        )

    return install


def callback(user, provider=PROVIDER_KEY, code="code-1", state=None, client=None, with_state_cookie=True):
    factory = APIRequestFactory()
    url = f"/api/identity/auth/oauth/{provider}/callback"
    state_value = state if state is not None else issue_state(provider)
    params = {"code": code, "state": state_value}
    request = factory.get(url, params)
    # 登录 CSRF 防护：authorize 下发的 state 写入浏览器会话 Cookie，
    # 回调请求须回传一致值（with_state_cookie=False 模拟缺失/不一致）
    if with_state_cookie:
        request.COOKIES[OAUTH_STATE_COOKIE] = state_value
    else:
        request.COOKIES[OAUTH_STATE_COOKIE] = "not-the-issued-state"
    if user is not None:
        force_authenticate(request, user=user)
    return OAuthCallbackAPIView.as_view()(request, provider=provider)


class TestCompleteLoginSingleEntry:
    @pytest.mark.parametrize(
        "login_type", [UserLoginLog.LoginTypeChoices.USERNAME, UserLoginLog.LoginTypeChoices.OAUTH]
    )
    def test_mfa_required_returns_response(self, superuser, monkeypatch, login_type):
        """MFA 开启时任何路径都必须返回 MFA 响应（漏接即后门）。"""
        monkeypatch.setattr("identity.services.auth_login.is_login_mfa_required", lambda user: True)
        monkeypatch.setattr("identity.services.auth_login.get_login_mfa_methods", lambda user, request: ["otp"])
        request = APIRequestFactory().post("/api/identity/login")
        request.user = superuser
        response = complete_login(request, superuser, login_type=login_type)
        assert response is not None
        assert response.data["data"]["mfa_required"] is True

    def test_no_mfa_runs_success_hook(self, superuser, monkeypatch):
        """未开启 MFA：走登录成功链路（日志/会话/提醒），不返回 MFA 响应。"""
        monkeypatch.setattr("identity.services.auth_login.is_login_mfa_required", lambda user: False)
        called = {}
        monkeypatch.setattr(
            "identity.services.auth_login.login_success",
            lambda request, user_obj, login_type=None, save_log=True: called.update(
                {"user": user_obj, "login_type": login_type}
            ),
        )
        request = APIRequestFactory().post("/api/identity/login")
        request.user = superuser
        assert complete_login(request, superuser) is None
        assert called["user"] == superuser


class TestState:
    def test_state_one_time(self):
        state = issue_state(PROVIDER_KEY)
        assert consume_state(state) == PROVIDER_KEY
        # 一次性：二次消费失效（重放防护）
        assert consume_state(state) is None

    def test_state_expired(self):
        cache.clear()
        state = issue_state(PROVIDER_KEY)
        # 直接 deletes 模拟过期（FakeRedis 不支持 TTL 快进）
        cache.delete(f"oauth_state_{state}")
        assert consume_state(state) is None
        assert OAUTH_STATE_TTL == 300

    def test_callback_rejects_state_mismatch(self, superuser, oauth_config, stub_idp):
        """state 与 provider 不匹配：拒绝（跨 provider 重放）。"""
        stub_idp(FakeClient())
        response = callback(superuser, state=issue_state("other-idp"))
        assert response.data["code"] == OAUTH_ERROR_CODE

    def test_callback_rejects_missing_state_cookie(self, superuser, oauth_config, stub_idp):
        """登录 CSRF 防护：state 与浏览器会话 Cookie 不一致（缺失/错值）一律拒绝。

        阻断「攻击者拿自己未消费的 (code, state) 诱导受害者浏览器访问回调」
        把受害者静默登录到攻击者账号的攻击面。
        """
        stub_idp(FakeClient())
        response = callback(superuser, with_state_cookie=False)
        assert response.data["code"] == OAUTH_ERROR_CODE
        # 不一致不消费 state：留待自然过期（不能被拒绝路径清掉合法用户的 state）
        assert not UserOAuthBinding.objects.exists()

    def test_callback_rejects_missing_code(self, superuser, oauth_config, stub_idp):
        stub_idp(FakeClient())
        response = callback(superuser, code="")
        assert response.data["code"] == OAUTH_ERROR_CODE

    def test_state_cookie_compare_handles_non_ascii(self):
        """非 ASCII state/Cookie 不得让常量时间比较抛 TypeError（回调会打成 500）。"""
        from types import SimpleNamespace

        from identity.utils.oauth import check_state_cookie

        request = SimpleNamespace(COOKIES={OAUTH_STATE_COOKIE: "中文"})
        assert check_state_cookie(request, "中文") is True
        assert check_state_cookie(request, "abc") is False
        assert check_state_cookie(SimpleNamespace(COOKIES={}), "中文") is False


class TestAuthorizeUrl:
    def test_build_authorize_url(self):
        url = build_authorize_url(PROVIDER, "https://app/cb", "state-1")
        assert url.startswith("https://idp.example.com/authorize?")
        assert "client_id=client-1" in url
        assert "state=state-1" in url


class TestProvidersApi:
    def test_secret_masked(self, oauth_config):
        request = APIRequestFactory().get("/api/identity/auth/oauth/providers")
        response = OAuthProvidersAPIView.as_view()(request)
        providers = response.data["data"]["providers"]
        assert providers and providers[0]["key"] == PROVIDER_KEY
        assert "client_secret" not in providers[0]

    def test_disabled_provider_hidden(self, oauth_config):
        from system.models import SystemConfig

        disabled = dict(PROVIDER, enabled=False)
        SystemConfig.objects.filter(key="OAUTH_PROVIDERS").update(value=[disabled])
        cache.clear()
        request = APIRequestFactory().get("/api/identity/auth/oauth/providers")
        response = OAuthProvidersAPIView.as_view()(request)
        assert response.data["data"]["providers"] == []


class TestCallbackBinding:
    def test_unbound_and_auto_create_off(self, superuser, oauth_config, stub_idp):
        stub_idp(FakeClient())
        response = callback(superuser)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserOAuthBinding.objects.exists()

    def test_unbound_auto_create_on(self, superuser, oauth_config, stub_idp):
        """auto_create：按 provider_subject 规则建号 + 绑定 + 登录成功（走 complete_login）。"""
        from system.models import SystemConfig

        SystemConfig.objects.filter(key="OAUTH_PROVIDERS").update(value=[dict(PROVIDER, auto_create=True)])
        cache.clear()
        stub_idp(FakeClient())
        response = callback(None)
        assert response.data["code"] == 1000, response.data
        binding = UserOAuthBinding.objects.get()
        assert binding.subject == "subject-1"
        # 自动建号无可用密码（防本地口令爆破）
        assert not binding.user.has_usable_password()
        assert "access" in response.data["data"]

    def test_bound_user_login_writes_oauth_log(self, superuser, oauth_config, stub_idp):
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")
        stub_idp(FakeClient())
        response = callback(None)
        assert response.data["code"] == 1000
        assert (
            UserLoginLog.objects.filter(creator_id=None, login_type=UserLoginLog.LoginTypeChoices.OAUTH).exists()
            or UserLoginLog.objects.exists()
        )

    def test_idp_failure_readable(self, superuser, oauth_config, stub_idp):
        """IdP 故障/拒绝：可读文案，不回显原始报文。"""
        stub_idp(FakeClient(error=True))
        response = callback(superuser)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert "Traceback" not in str(response.data["detail"])

    def test_incomplete_userinfo_rejected(self, superuser, oauth_config, stub_idp):
        stub_idp(FakeClient(userinfo={"nickname": "no-sub"}))
        response = callback(superuser)
        assert response.data["code"] == OAUTH_ERROR_CODE

    def test_disabled_user_rejected(self, superuser, oauth_config, stub_idp):
        superuser.is_active = False
        superuser.save(update_fields=["is_active"])
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")
        stub_idp(FakeClient())
        response = callback(None)
        assert response.data["code"] == OAUTH_ERROR_CODE

    def test_recycled_user_rejected(self, superuser, oauth_config, stub_idp):
        """回收站（软删）账号：绑定行仍在但登录必须拒绝。

        binding.user 走关系取值，不命中 UserInfo 的软删管理器，软删后 is_active 仍为 True；
        只判 is_active 会让删号后仍走完登录链路（登记会话 / 写登录日志 / 签发 JWT）。
        """
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")
        superuser.delete()
        stub_idp(FakeClient())
        response = callback(None)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserLoginLog.objects.filter(login_type=UserLoginLog.LoginTypeChoices.OAUTH).exists()


class TestAutoCreateRace:
    """auto_create 首登并发：撞 ``(provider, subject)`` 唯一约束后回查既有绑定继续登录。

    历史实现只在 savepoint 内建号、没有 IntegrityError 兜底：同一 IdP 身份的两个
    回调同时首登时，后到者直接 500，用户看到「登录失败」而不是「账号已建好」。
    """

    def test_conflicting_binding_reuses_existing(self, normal_user, oauth_config, stub_idp, monkeypatch):
        from django.db import IntegrityError

        from identity.models import UserInfo
        from identity.views.auth import oauth as oauth_views
        from system.models import SystemConfig

        SystemConfig.objects.filter(key="OAUTH_PROVIDERS").update(value=[dict(PROVIDER, auto_create=True)])
        cache.clear()
        winner = UserOAuthBinding.objects.create(user=normal_user, provider=PROVIDER_KEY, subject="subject-1")

        lookups = {"count": 0}
        real_lookup = oauth_views._existing_binding

        def racing_lookup(provider, subject):
            lookups["count"] += 1
            # 前两次（视图预查 + 建号前复查）看不到对手尚未提交的行
            return None if lookups["count"] <= 2 else real_lookup(provider, subject)

        def conflicting_create(**kwargs):
            raise IntegrityError("duplicate key value violates unique constraint")

        monkeypatch.setattr(oauth_views, "_existing_binding", racing_lookup)
        monkeypatch.setattr(UserOAuthBinding.objects, "create", conflicting_create)
        stub_idp(FakeClient())
        response = callback(None)

        assert response.data["code"] == 1000, response.data
        assert UserOAuthBinding.objects.count() == 1
        assert UserOAuthBinding.objects.get().pk == winner.pk
        # 冲突分支不留半个账号：savepoint 回滚的建号行必须消失
        assert not UserInfo.objects.filter(username__startswith=f"{PROVIDER_KEY}_").exists()


def _encrypted_password(user, raw: str) -> str:
    """按前端口径加密口令（测试设置默认开启传输加密）。"""
    return AESCipherV2(user.username).encrypt(raw.encode("utf-8")).decode()


class TestBindingsAndUnbind:
    def test_bindings_scoped_to_self(self, superuser, normal_user, oauth_config):
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="s-admin")
        mine = UserOAuthBinding.objects.create(user=normal_user, provider=PROVIDER_KEY, subject="s-user")

        request = APIRequestFactory().get("/api/identity/auth/oauth/bindings")
        force_authenticate(request, user=normal_user)
        response = OAuthBindingsAPIView.as_view()(request)
        rows = response.data["data"]
        assert [str(row["pk"]) for row in rows] == [str(mine.pk)]

    def test_unbind_requires_password(self, superuser, oauth_config):
        binding = UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="s1")
        request = APIRequestFactory().delete(
            "/api/identity/auth/oauth/bindings",
            {"password": _encrypted_password(superuser, "wrong-password")},
            format="json",
        )
        force_authenticate(request, user=superuser)
        response = OAuthUnbindAPIView.as_view()(request, pk=str(binding.pk))
        assert response.data["code"] != 1000
        assert UserOAuthBinding.objects.filter(pk=binding.pk).exists()

    def test_unbind_last_login_method_blocked(self, superuser, oauth_config):
        """无密码账号只绑一个第三方：解绑即自锁，必须拒绝。"""
        superuser.set_unusable_password()
        superuser.save(update_fields=["password"])
        binding = UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="s1")

        request = APIRequestFactory().delete(
            "/api/identity/auth/oauth/bindings",
            {"password": _encrypted_password(superuser, "any")},
            format="json",
        )
        force_authenticate(request, user=superuser)
        # 口令校验用的是真实 authenticate，无密码账号必然失败；此处断言"不会因解绑而失联"
        response = OAuthUnbindAPIView.as_view()(request, pk=str(binding.pk))
        assert response.data["code"] != 1000
        assert UserOAuthBinding.objects.filter(pk=binding.pk).exists()
        assert not UserOAuthBinding.user_has_other_login_method(superuser, exclude_pk=binding.pk)

    def test_unbind_success(self, superuser, oauth_config):
        superuser.set_password("Unbind-Pwd-2026!")
        superuser.save(update_fields=["password"])
        binding = UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="s1")

        request = APIRequestFactory().delete(
            "/api/identity/auth/oauth/bindings",
            {"password": _encrypted_password(superuser, "Unbind-Pwd-2026!")},
            format="json",
        )
        force_authenticate(request, user=superuser)
        response = OAuthUnbindAPIView.as_view()(request, pk=str(binding.pk))
        assert response.data["code"] == 1000
        assert not UserOAuthBinding.objects.filter(pk=binding.pk).exists()

    def test_unbind_accepts_encrypted_password(self, superuser, oauth_config, settings):
        """传输加密开启时按密文解绑：前端提交 AESCipherV2(username) 加密串。"""
        settings.SECURITY_USER_PASSWORD_ENCRYPTED_ENABLED = True
        superuser.set_password("Unbind-Pwd-2026!")
        superuser.save(update_fields=["password"])
        binding = UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="s1")
        cipher = AESCipherV2(superuser.username)
        encrypted = cipher.encrypt(b"Unbind-Pwd-2026!").decode()

        request = APIRequestFactory().delete(
            "/api/identity/auth/oauth/bindings", {"password": encrypted}, format="json"
        )
        force_authenticate(request, user=superuser)
        response = OAuthUnbindAPIView.as_view()(request, pk=str(binding.pk))
        assert response.data["code"] == 1000
        assert not UserOAuthBinding.objects.filter(pk=binding.pk).exists()

    def test_unbind_others_binding_not_found(self, superuser, normal_user, oauth_config):
        others = UserOAuthBinding.objects.create(user=normal_user, provider=PROVIDER_KEY, subject="s-other")
        request = APIRequestFactory().delete("/api/identity/auth/oauth/bindings", {"password": "x"}, format="json")
        force_authenticate(request, user=superuser)
        response = OAuthUnbindAPIView.as_view()(request, pk=str(others.pk))
        assert response.data["code"] != 1000
        assert UserOAuthBinding.objects.filter(pk=others.pk).exists()


class TestBindFlow:
    """个人中心「第三方账号」绑定链路：state 归属校验 / 绑定不登录 / 唯一性兜底。

    绑定与登录的区别只在 state 意图：绑定 state 由已登录用户发起、载荷带本人 pk，
    回调命中后只建绑定不下发 token（相对地，登录 state 永远走登录链路）。
    """

    @staticmethod
    def bind_authorize(user, provider=PROVIDER_KEY):
        request = APIRequestFactory().get(f"/api/identity/auth/oauth/{provider}/bind-authorize")
        if user is not None:
            force_authenticate(request, user=user)
        return OAuthBindAuthorizeAPIView.as_view()(request, provider=provider)

    def test_bind_authorize_requires_login(self, api_client):
        """未登录不能拿绑定 state（个人凭证口径，白名单路径仍需认证）。

        用 api_client 而非 APIRequestFactory：认证失败走异常处理器（set_rollback），
        与 oauth_config 的库操作 fixture 组合会污染测试事务。
        """
        response = api_client.get(f"/api/identity/auth/oauth/{PROVIDER_KEY}/bind-authorize")
        assert response.status_code in (401, 403)

    def test_bind_flow_binds_current_user_without_login(self, superuser, oauth_config, stub_idp):
        stub_idp(FakeClient())
        authorize = self.bind_authorize(superuser)
        assert authorize.data["code"] == 1000, authorize.data
        assert PROVIDER["authorize_url"] in authorize.data["data"]["url"]
        state = authorize.data["data"]["state"]

        response = callback(superuser, state=state)
        assert response.data["code"] == 1000, response.data
        assert response.data["data"]["bound"] is True
        # 绑定不登录：不下发 token、不写登录日志
        assert "access" not in response.data["data"]
        assert not UserLoginLog.objects.exists()
        binding = UserOAuthBinding.objects.get()
        assert binding.user_id == superuser.pk
        assert binding.subject == "subject-1"

    def test_bind_state_belongs_to_issuer(self, superuser, normal_user, oauth_config, stub_idp):
        """state 由 A 发起、回调以 B 身份完成：拒绝（防把 IdP 身份绑到他人账号）。"""
        stub_idp(FakeClient())
        state = issue_bind_state(PROVIDER_KEY, superuser.pk)
        response = callback(normal_user, state=state)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserOAuthBinding.objects.exists()

    def test_bind_requires_authenticated_request(self, superuser, oauth_config, stub_idp):
        """回调无登录态（会话过期）：拒绝且不建绑定。"""
        stub_idp(FakeClient())
        state = issue_bind_state(PROVIDER_KEY, superuser.pk)
        response = callback(None, state=state)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserOAuthBinding.objects.exists()

    def test_bind_state_one_time(self):
        state = issue_bind_state(PROVIDER_KEY, 1)
        payload = consume_bind_state(state)
        assert payload == {"provider": PROVIDER_KEY, "user_pk": "1"}
        assert consume_bind_state(state) is None

    def test_bind_idempotent_when_already_bound_to_self(self, superuser, oauth_config, stub_idp):
        """同一 IdP 身份已绑本人：幂等成功（already=True），不产生第二条绑定。"""
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")
        stub_idp(FakeClient())
        state = issue_bind_state(PROVIDER_KEY, superuser.pk)
        response = callback(superuser, state=state)
        assert response.data["code"] == 1000
        assert response.data["data"]["already"] is True
        assert UserOAuthBinding.objects.count() == 1

    def test_bind_rejects_subject_bound_to_other_account(self, superuser, normal_user, oauth_config, stub_idp):
        """同一 IdP 身份已绑他人：拒绝（(provider, subject) 全局唯一）。"""
        UserOAuthBinding.objects.create(user=normal_user, provider=PROVIDER_KEY, subject="subject-1")
        stub_idp(FakeClient())
        state = issue_bind_state(PROVIDER_KEY, superuser.pk)
        response = callback(superuser, state=state)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserOAuthBinding.objects.filter(user=superuser).exists()

    def test_bind_state_not_reusable_after_provider_mismatch(self, superuser, oauth_config, stub_idp):
        """state 与 provider 不匹配：拒绝（跨 provider 重放防护）。"""
        stub_idp(FakeClient())
        state = issue_bind_state("other-idp", superuser.pk)
        response = callback(superuser, state=state)
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserOAuthBinding.objects.exists()

    def test_login_state_walks_login_path(self, superuser, oauth_config, stub_idp):
        """登录 state（含已登录请求）不会被当成绑定：不会凭空建立绑定。"""
        stub_idp(FakeClient())
        response = callback(superuser, state=issue_state(PROVIDER_KEY))
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserOAuthBinding.objects.exists()


class TestProviderConfigValidation:
    def test_https_required(self):
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            validate_providers([dict(PROVIDER, authorize_url="http://idp.example.com/authorize")])

    def test_duplicate_key_rejected(self):
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            validate_providers([dict(PROVIDER), dict(PROVIDER, name="Another")])

    def test_enabled_requires_secret(self):
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            validate_providers([{**PROVIDER, "client_secret": ""}])

    def test_valid_config(self):
        assert validate_providers([dict(PROVIDER)])[0]["key"] == PROVIDER_KEY


class TestAuthorizeEndpointProbe:
    """非 OIDC provider 的连通性探测：只回报状态码，异常统一映射为可读文案。"""

    def test_reports_status_code_without_following_redirects(self, monkeypatch):
        from types import SimpleNamespace

        from identity.utils.oauth import probe_authorize_endpoint

        calls = {}

        def fake_request(method, url, **kwargs):
            calls.update({"method": method, "url": url, **kwargs})
            return SimpleNamespace(status_code=302)

        monkeypatch.setattr("identity.utils.oauth._pinned_request", fake_request)
        result = probe_authorize_endpoint(dict(PROVIDER))
        assert result == {"authorize_url": PROVIDER["authorize_url"], "status_code": 302}
        assert calls["max_redirects"] == 0

    def test_missing_authorize_url_raises(self):
        from identity.utils.oauth import probe_authorize_endpoint

        with pytest.raises(OAuthError):
            probe_authorize_endpoint({"authorize_url": ""})

    def test_network_error_maps_to_readable_detail(self, monkeypatch):
        from identity.utils.oauth import probe_authorize_endpoint

        def boom(*args, **kwargs):
            raise OSError("network down")

        monkeypatch.setattr("identity.utils.oauth._pinned_request", boom)
        with pytest.raises(OAuthError) as exc_info:
            probe_authorize_endpoint(dict(PROVIDER))
        assert "network down" not in str(exc_info.value)


class TestUsernameUniqueness:
    def test_make_unique_username_avoids_collision(self, superuser, oauth_config):
        """同名 subject 依次加序号：绝不覆盖既有账号（命名劫持防护）。"""
        from identity.models import UserInfo

        UserInfo.objects.create_user(username="idp_dup", password="Dup-Pwd-2026!")
        first = make_unique_username("idp", "dup")
        UserInfo.objects.create_user(username=first, password="Dup-Pwd-2026!")
        second = make_unique_username("idp", "dup")
        assert first == "idp_dup_2"
        assert second not in (first, "idp_dup")

    def test_make_unique_username_avoids_recycled_collision(self, superuser, oauth_config):
        """回收站用户名仍占唯一约束：只查活动行会在命中软删账号时建号 500。"""
        from identity.models import UserInfo

        recycled = UserInfo.objects.create_user(username="idp_dup", password="Dup-Pwd-2026!")
        recycled.delete()
        assert UserInfo.objects.filter(username="idp_dup").exists() is False
        assert UserInfo.all_objects.filter(username="idp_dup").exists() is True
        assert make_unique_username("idp", "dup") == "idp_dup_2"


def test_oauth_error_carries_readable_detail():
    """OAuthError 只带面向用户的文案（IdP 原始报文不回显）。"""
    error = OAuthError("readable")
    assert error.detail == "readable"
    assert str(error) == "readable"


class TestCallbackMustChangePassword:
    """第三方登录响应与本地密码登录同口径携带 must_change_password 标记。"""

    def _bind_superuser(self, superuser):
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")

    def test_must_change_password_user_flagged(self, superuser, oauth_config, stub_idp):
        self._bind_superuser(superuser)
        superuser.must_change_password = True
        superuser.save(update_fields=["must_change_password"])
        stub_idp(FakeClient())
        response = callback(None)
        assert response.data["code"] == 1000, response.data
        assert response.data["data"]["must_change_password"] is True

    def test_normal_user_not_flagged(self, superuser, oauth_config, stub_idp):
        self._bind_superuser(superuser)
        stub_idp(FakeClient())
        response = callback(None)
        assert response.data["code"] == 1000, response.data
        assert response.data["data"]["must_change_password"] is False
