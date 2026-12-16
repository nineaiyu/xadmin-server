# -*- coding: utf-8 -*-
"""OAuth / OIDC 关键不变量特征测试（只锁定既有安全语义，不改实现）。

五条不变量（每条都对应一个「放宽即等于开后门」的判定）：

1. **授权码只消费一次**：只读校验不消费，原子消费第二次必为空；
2. **绑定 / PKCE 不符不烧码**：绑定不符被拒后，合法持有方仍能用同一凭证完成流程
   （拒绝路径不构成对合法方的拒绝服务面）；三条拒绝面各一例——PKCE 校验失败、
   登录 state 与浏览器 Cookie 不一致、绑定 state 归属不符；
3. **软删账号 fail-closed**：回收站账号一律不得走完登录链路、换码或续签 refresh；
4. **scope 收紧交集为空拒绝**：交集为空不得回退成「空 scope = 不限」；
5. **nonce 缺失 fail-closed**：nonce 一次性且与 state 绑定，OIDC 换码后必须以
   ``require_nonce=True`` 取身份（回调取不到即拒绝）。

第三方登录（`identity/utils/oauth.py`）与开放平台授权码（`open_platform/services/open_oauth.py`）
两条链路都在此处按不变量收口；各自的实现细节仍由既有单测覆盖。
"""

import base64
import hashlib
import secrets
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.cache import cache
from open_platform.services.open_oauth import (
    consume_authorize_code,
    exchange_authorization_code,
    issue_authorize_code,
    narrow_scopes,
    peek_authorize_code,
    rotate_refresh_token,
)
from rest_framework.test import APIRequestFactory, force_authenticate

from audit.models.log import UserLoginLog
from identity.models import UserInfo
from identity.models.oauth import UserOAuthBinding
from identity.models.token import ApiApplication, PersonalAccessToken
from identity.utils.oauth import (
    OAUTH_STATE_COOKIE,
    consume_nonce,
    issue_bind_state,
    issue_nonce,
    issue_state,
    peek_bind_state,
)
from identity.views.auth.oauth import OAUTH_ERROR_CODE, OAuthCallbackAPIView

pytestmark = pytest.mark.django_db

CALLBACK = "https://client.example.com/cb"
SCOPE = "api/identity/user"
PROVIDER_KEY = "invariant-idp"
PROVIDER = {
    "key": PROVIDER_KEY,
    "name": "Invariant IdP",
    "enabled": True,
    "client_id": "invariant-client",
    "client_secret": "invariant-secret",
    "authorize_url": "https://idp.example.com/authorize",
    "token_url": "https://idp.example.com/token",
    "userinfo_url": "https://idp.example.com/userinfo",
    "subject_field": "sub",
    "auto_create": False,
}


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _StubIdP:
    """离线 IdP 桩：换码与 userinfo 都返回固定载荷（sub 与绑定行一致）。"""

    def __init__(self, userinfo=None):
        self.userinfo = {"sub": "subject-1", "nickname": "Nick"} if userinfo is None else userinfo

    def post(self, url, data=None, timeout=None):
        return _FakeResponse({"access_token": "token-1"})

    def get(self, url, headers=None, timeout=None):
        return _FakeResponse(self.userinfo)


@pytest.fixture
def provider_config():
    """写入一份启用中的第三方登录 provider 配置（直接落库，跳过种子）。"""
    from system.models import SystemConfig

    SystemConfig.objects.update_or_create(
        key="OAUTH_PROVIDERS", defaults={"value": [dict(PROVIDER)], "is_active": True}
    )
    cache.clear()
    yield
    SystemConfig.objects.filter(key="OAUTH_PROVIDERS").delete()
    cache.clear()


@pytest.fixture
def stub_idp(monkeypatch):
    """替换出站缝（固定解析连接那一层）：让换码 / userinfo 完全离线。"""
    holder = {}

    def install(client):
        holder["client"] = client
        monkeypatch.setattr(
            "identity.utils.oauth._pinned_request",
            lambda method, url, **kwargs: getattr(holder["client"], method.lower())(url, **kwargs),
        )

    return install


@pytest.fixture
def application():
    """开放平台应用：回调地址与 scope 已登记（授权码链路的客户端）。"""
    return ApiApplication.objects.create(
        name="不变量测试应用",
        client_id=f"app_inv_{uuid4().hex[:8]}",
        client_secret_hash="0" * 64,
        client_secret_prefix="app_inv",
        callback_urls=[CALLBACK],
        scopes=[SCOPE],
    )


def _callback(user=None, *, code="code-1", state, cookie="__same__"):
    """构造第三方登录回调请求：Cookie 缺省与 query 中的 state 一致。"""
    request = APIRequestFactory().get(
        f"/api/identity/auth/oauth/{PROVIDER_KEY}/callback", {"code": code, "state": state}
    )
    request.COOKIES[OAUTH_STATE_COOKIE] = state if cookie == "__same__" else cookie
    if user is not None:
        force_authenticate(request, user=user)
    return OAuthCallbackAPIView.as_view()(request, provider=PROVIDER_KEY)


def _pkce_pair():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class TestAuthorizeCodeSingleUse:
    """授权码一次性：只读校验不消费，原子消费后第二轮一律拿不到载荷。"""

    def test_peek_is_readonly_and_consume_is_single_use(self, application, superuser):
        code = issue_authorize_code(superuser, application, CALLBACK, [SCOPE], "", "S256")
        # 只读校验可重复：换码前的绑定校验不得消耗授权码
        assert peek_authorize_code(code)["redirect_uri"] == CALLBACK
        assert peek_authorize_code(code)["user_pk"] == superuser.pk
        consumed = consume_authorize_code(code)
        assert consumed is not None and consumed["redirect_uri"] == CALLBACK
        # 一次性：第二次原子消费与只读取值都不得命中
        assert consume_authorize_code(code) is None
        assert peek_authorize_code(code) is None


class TestBindingMismatchDoesNotBurnCode:
    """绑定 / PKCE 不符一律拒绝，但**不消耗授权码**：合法持有方仍能用同一码完成换发。"""

    def test_pkce_mismatch_keeps_code_usable(self, application, superuser):
        verifier, challenge = _pkce_pair()
        code = issue_authorize_code(superuser, application, CALLBACK, [SCOPE], challenge, "S256")
        payload, error = exchange_authorization_code(application, code, CALLBACK, "wrong-verifier")
        assert payload is None and error[0] == "invalid_grant"
        assert peek_authorize_code(code) is not None
        issued, error = exchange_authorization_code(application, code, CALLBACK, verifier)
        assert error is None and issued["token_type"] == "Pat"

    def test_redirect_mismatch_keeps_code_usable(self, application, superuser):
        code = issue_authorize_code(superuser, application, CALLBACK, [SCOPE], "", "S256")
        payload, error = exchange_authorization_code(application, code, "https://evil.example.com/cb", "")
        assert payload is None and error[0] == "invalid_grant"
        assert peek_authorize_code(code) is not None
        issued, error = exchange_authorization_code(application, code, CALLBACK, "")
        assert error is None and issued["token_type"] == "Pat"

    def test_state_cookie_mismatch_keeps_login_state_usable(self, superuser, provider_config, stub_idp):
        """登录 CSRF 防护命中时拒绝登录，但 state 不被消费（留待合法浏览器重试）。"""
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")
        stub_idp(_StubIdP())
        state = issue_state(PROVIDER_KEY)
        denied = _callback(state=state, cookie="not-the-issued-state")
        assert denied.data["code"] == OAUTH_ERROR_CODE
        assert not UserLoginLog.objects.filter(login_type=UserLoginLog.LoginTypeChoices.OAUTH).exists()
        # 同一 state 在 Cookie 一致的回调里仍可完成登录：拒绝路径没有烧掉它
        allowed = _callback(state=state)
        assert allowed.data["code"] == 1000, allowed.data

    def test_bind_state_owner_mismatch_keeps_state_usable(self, superuser, normal_user, provider_config, stub_idp):
        """绑定 state 归属不符（B 拿 A 的 state 回调）被拒，state 仍归 A 可用。"""
        stub_idp(_StubIdP())
        state = issue_bind_state(PROVIDER_KEY, superuser.pk)
        denied = _callback(normal_user, state=state)
        assert denied.data["code"] == OAUTH_ERROR_CODE
        assert peek_bind_state(state) is not None
        assert not UserOAuthBinding.objects.exists()
        allowed = _callback(superuser, state=state)
        assert allowed.data["code"] == 1000, allowed.data
        assert allowed.data["data"]["bound"] is True
        assert UserOAuthBinding.objects.get().user_id == superuser.pk


class TestUnbindMalformedPk:
    """解绑接口的主键来自自由路径段：畸形值必须是可读的「不存在」，不能 500。"""

    def test_malformed_binding_pk_is_reported_as_missing(self, superuser):
        from identity.views.auth.oauth import OAuthUnbindAPIView

        request = APIRequestFactory().delete("/api/identity/auth/oauth/bindings/not-a-pk")
        force_authenticate(request, user=superuser)
        response = OAuthUnbindAPIView.as_view()(request, pk="not-a-pk")
        assert response.data["code"] == 1001


class TestSoftDeletedAccountFailClosed:
    """回收站（软删）账号：软删不重置启用位，判定必须显式看 deleted_at。"""

    def test_soft_deleted_bound_account_cannot_login(self, superuser, provider_config, stub_idp):
        UserOAuthBinding.objects.create(user=superuser, provider=PROVIDER_KEY, subject="subject-1")
        superuser.delete()
        # 软删只置 deleted_at，is_active 仍为 True：只判 is_active 会让删号后仍能登录
        UserInfo.all_objects.filter(pk=superuser.pk).update(is_active=True)
        stub_idp(_StubIdP())
        response = _callback(None, state=issue_state(PROVIDER_KEY))
        assert response.data["code"] == OAUTH_ERROR_CODE
        assert not UserLoginLog.objects.filter(login_type=UserLoginLog.LoginTypeChoices.OAUTH).exists()

    def test_soft_deleted_user_cannot_exchange_code(self, application, superuser):
        code = issue_authorize_code(superuser, application, CALLBACK, [SCOPE], "", "S256")
        superuser.delete()
        payload, error = exchange_authorization_code(application, code, CALLBACK, "")
        assert payload is None and error[0] == "invalid_grant"
        assert not PersonalAccessToken.objects.filter(api_application=application).exists()

    def test_soft_deleted_user_cannot_rotate_refresh(self, application, superuser):
        code = issue_authorize_code(superuser, application, CALLBACK, [SCOPE], "", "S256")
        issued, error = exchange_authorization_code(application, code, CALLBACK, "")
        assert error is None
        superuser.delete()
        rotated, error = rotate_refresh_token(application, issued["refresh_token"])
        assert rotated is None and error[0] == "invalid_grant"
        assert PersonalAccessToken.objects.filter(api_application=application).count() == 1


class TestScopeTighteningFailClosed:
    """scope 收紧：旧范围不得续命，交集为空按失效处理（空清单的语义是「不限」）。"""

    def test_narrow_scopes_returns_none_when_intersection_empty(self, application):
        assert narrow_scopes(application, ["api/demo/book"]) is None

    def test_narrow_scopes_keeps_intersection_only(self, application):
        assert narrow_scopes(application, [SCOPE, "api/demo/book"]) == ["^(?:/api/identity/user)(/.*)?$"]

    def test_unlimited_application_scope_passes_through(self, application):
        """应用 scope 为空 = 不限：原样返回，不得误判成「交集为空」。"""
        application.scopes = []
        assert narrow_scopes(application, [SCOPE]) == [SCOPE]

    def test_tightened_application_scope_rejects_exchange(self, application, superuser):
        code = issue_authorize_code(superuser, application, CALLBACK, [SCOPE], "", "S256")
        ApiApplication.objects.filter(pk=application.pk).update(scopes=["^(?:/api/identity/dept)(/.*)?$"])
        application.refresh_from_db()
        payload, error = exchange_authorization_code(application, code, CALLBACK, "")
        assert payload is None and error[0] == "invalid_grant"
        assert not PersonalAccessToken.objects.filter(api_application=application).exists()


class TestNonceFailClosed:
    """nonce 一次性且与 state 绑定；OIDC 换码后必须以 require_nonce=True 取身份。"""

    def test_nonce_is_single_use_and_bound_to_state(self):
        state = issue_state(PROVIDER_KEY)
        other = issue_state(PROVIDER_KEY)
        nonce = issue_nonce(state)
        # 与 state 绑定：别的 state 取不到该 nonce，原 state 仍可取到
        assert consume_nonce(other) is None
        assert consume_nonce(state) == nonce
        # 一次性：已消费即取不到，回调据此 fail-closed（不得降级为不校验）
        assert consume_nonce(state) is None

    def test_oidc_identity_is_fetched_with_required_nonce(self, monkeypatch):
        from identity.views.auth import oauth as oauth_views

        captured = {}

        def fake_identity(config, payload, nonce=None, **kwargs):
            captured.update({"nonce": nonce, "require_nonce": kwargs.get("require_nonce")})
            return "subject-1", {"sub": "subject-1"}

        monkeypatch.setattr(oauth_views, "prepare_oidc_provider", lambda config, http_client=None: config)
        monkeypatch.setattr(oauth_views, "exchange_code", lambda *args, **kwargs: {"id_token": "id-token"})
        monkeypatch.setattr(oauth_views, "fetch_oidc_identity", fake_identity)
        request = SimpleNamespace(scheme="https", get_host=lambda: "testserver")
        subject, userinfo = oauth_views._fetch_identity(
            request, PROVIDER_KEY, {"flavor": "oidc", "key": PROVIDER_KEY}, "code-1", nonce="n-1"
        )
        assert subject == "subject-1" and userinfo["sub"] == "subject-1"
        assert captured == {"nonce": "n-1", "require_nonce": True}
