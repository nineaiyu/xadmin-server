# -*- coding: utf-8 -*-
"""OAuth 2.0 授权码模式：授权流程 / PKCE / refresh 轮换 / 撤销 / 四级授权联动。

纪律：token/revoke 匿名可达（凭证即身份）；access 是 PAT（creator = 授权用户），
因此四级授权对 OAuth 凭证同样生效（关键红线：OAuth 不绕过应用授权）。
"""

import base64
import hashlib
import json
import secrets
from urllib.parse import urlencode

import pytest
from rest_framework.test import APIClient

from audit.models.log import OperationLog
from identity.models.token import ApiApplication, OAuthRefreshToken, PersonalAccessToken

pytestmark = pytest.mark.django_db

APPS_URL = "/api/identity/api-applications"
OAUTH_URL = "/api/identity/open/oauth"
CALLBACK = "https://example.com/cb"
USER_URL = "/api/identity/user"


def _create_application(client, **payload):
    data = {"name": "OAuth 应用", "rate_limit_per_minute": 0, "callback_urls": [CALLBACK]}
    data.update(payload)
    resp = client.post(APPS_URL, data, format="json")
    assert resp.status_code == 201, resp.data
    return resp.data["data"]


def _pkce_pair():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("utf-8")).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _authorize_params(application, **overrides):
    params = {
        "client_id": application["client_id"],
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "state": "st-123",
    }
    params.update(overrides)
    return params


def _approve(client, application, **overrides):
    payload = _authorize_params(application, **overrides)
    payload["approved"] = True
    resp = client.post(f"{OAUTH_URL}/approve", payload, format="json")
    assert resp.data["code"] == 1000, resp.data
    return resp.data["data"]


def _exchange(application, code, verifier="", redirect_uri=CALLBACK):
    return APIClient().post(
        f"{OAUTH_URL}/token",
        {
            "grant_type": "authorization_code",
            "client_id": application["client_id"],
            "client_secret": application["client_secret"],
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        format="json",
    )


def _pat_client(raw_token):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Pat {raw_token}")
    return client


class TestAuthorizeFlow:
    def test_authorize_returns_consent_data(self, auth_client):
        """同意页数据：scope 以可读形态展示（存储/判定为锚定正则，见收口）。"""
        application = _create_application(auth_client, scopes=["api/identity/user"])
        resp = auth_client.get(f"{OAUTH_URL}/authorize", _authorize_params(application))
        assert resp.data["code"] == 1000
        data = resp.data["data"]
        assert data["application"]["client_id"] == application["client_id"]
        assert data["scopes"] == ["/api/identity/user"]
        assert data["state"] == "st-123"
        assert data["user"]["username"] == "admin"

    def test_authorize_accepts_readable_scope_subset(self, auth_client):
        """请求范围按锚定口径比对：客户端按可读形态请求（api/identity/user）同样命中。"""
        application = _create_application(auth_client, scopes=["api/identity/user"])
        resp = auth_client.get(f"{OAUTH_URL}/authorize", _authorize_params(application, scope="api/identity/user"))
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["scopes"] == ["/api/identity/user"]

    def test_authorize_requires_login(self, api_client):
        resp = api_client.get(f"{OAUTH_URL}/authorize", {"client_id": "app_x", "redirect_uri": CALLBACK})
        assert resp.status_code == 401

    def test_authorize_unknown_client_returns_401(self, auth_client):
        """未知 client_id 与 token / revoke 端点同口径 401（客户端身份校验失败）。"""
        resp = auth_client.get(
            f"{OAUTH_URL}/authorize",
            {"client_id": "app_unknown", "redirect_uri": CALLBACK, "response_type": "code"},
        )
        assert resp.status_code == 401
        assert resp.data["data"]["error"] == "invalid_client"

    def test_authorize_rejects_unregistered_redirect(self, auth_client):
        application = _create_application(auth_client)
        resp = auth_client.get(
            f"{OAUTH_URL}/authorize", _authorize_params(application, redirect_uri="https://evil.com/cb")
        )
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_request"

    def test_authorize_rejects_out_of_scope(self, auth_client):
        application = _create_application(auth_client, scopes=["api/identity/user"])
        resp = auth_client.get(f"{OAUTH_URL}/authorize", _authorize_params(application, scope="api/identity/dept"))
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_scope"

    def test_deny_returns_access_denied_without_code(self, auth_client):
        application = _create_application(auth_client)
        payload = _authorize_params(application)
        payload["approved"] = False
        resp = auth_client.post(f"{OAUTH_URL}/approve", payload, format="json")
        assert resp.data["data"]["error"] == "access_denied"
        assert resp.data["data"]["code"] == ""
        assert OperationLog.objects.filter(module="OAuth", response_result="denied").exists()

    def test_full_flow_issues_tokens(self, auth_client, superuser):
        application = _create_application(auth_client, scopes=["api/identity/user"])
        verifier, challenge = _pkce_pair()
        approved = _approve(auth_client, application, code_challenge=challenge, code_challenge_method="S256")
        assert OperationLog.objects.filter(module="OAuth", response_result="approved").exists()

        resp = _exchange(application, approved["code"], verifier=verifier)
        assert resp.data["code"] == 1000, resp.data
        payload = resp.data["data"]
        assert payload["token_type"] == "Pat"
        assert payload["refresh_token"].startswith("aort_")
        # 签发凭证的 scope 为锚定形态（与库内应用 scope / PAT scope 同口径）
        assert payload["scope"] == ["^(?:/api/identity/user)(/.*)?$"]

        # access 走既有认证链（creator = 授权用户 = 超管），scope 生效
        client = _pat_client(payload["access_token"])
        assert client.get(USER_URL).status_code == 200
        assert client.get(APPS_URL).status_code == 403
        token_row = PersonalAccessToken.objects.get(name__startswith="oauth:")
        assert token_row.creator_id == superuser.pk

    def test_plain_pkce_rejected(self, auth_client):
        """plain 已移除（RFC 8252）：code_challenge_method=plain 直接 invalid_request。"""
        application = _create_application(auth_client)
        resp = auth_client.get(
            f"{OAUTH_URL}/authorize",
            _authorize_params(application, code_challenge="challenge-value", code_challenge_method="plain"),
        )
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_request"

    def test_legacy_plain_code_exchange_fails_closed(self, auth_client, superuser):
        """历史缓存中的 plain 授权码：兑换一律失败（不再按 plain 比对，fail-closed）。"""
        from django.core.cache import cache
        from open_platform.services.open_oauth import _code_cache_key

        application = _create_application(auth_client)
        verifier = "legacy-plain-verifier"
        code = "legacy-plain-code"
        cache.set(
            _code_cache_key(code),
            {
                "user_pk": superuser.pk,
                "application_pk": str(application["pk"]),
                "redirect_uri": CALLBACK,
                "scopes": [],
                "code_challenge": verifier,
                "code_challenge_method": "plain",
            },
            60,
        )
        resp = _exchange(application, code, verifier=verifier)
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_grant"

    def test_pkce_mismatch_rejected(self, auth_client):
        application = _create_application(auth_client)
        _verifier, challenge = _pkce_pair()
        approved = _approve(auth_client, application, code_challenge=challenge, code_challenge_method="S256")
        resp = _exchange(application, approved["code"], verifier="wrong-verifier")
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_grant"

    def test_authorization_code_is_single_use(self, auth_client):
        application = _create_application(auth_client)
        approved = _approve(auth_client, application)
        assert _exchange(application, approved["code"]).data["code"] == 1000
        second = _exchange(application, approved["code"])
        assert second.status_code == 400
        assert second.data["data"]["error"] == "invalid_grant"


class TestAuthorizationCodeBindingOrder:
    """换码顺序：先读取并校验绑定（client / redirect_uri / PKCE），通过后才原子消费。

    绑定不符时不消耗授权码——错误的重定向 / 客户端因此不构成对合法客户端的
    拒绝服务面；一次性与并发单胜者仍由「校验后原子消费」保证。
    """

    def test_redirect_mismatch_does_not_consume_code(self, auth_client):
        application = _create_application(auth_client)
        approved = _approve(auth_client, application)
        wrong = _exchange(application, approved["code"], redirect_uri="https://evil.example.com/cb")
        assert wrong.status_code == 400
        assert wrong.data["data"]["error"] == "invalid_grant"
        # 绑定不符未消费授权码：合法客户端仍能用同一个码换发
        assert _exchange(application, approved["code"]).data["code"] == 1000

    def test_other_client_does_not_consume_code(self, auth_client):
        application = _create_application(auth_client)
        other = _create_application(auth_client, name="另一个应用")
        approved = _approve(auth_client, application)
        resp = _exchange(other, approved["code"])
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_grant"
        assert _exchange(application, approved["code"]).data["code"] == 1000

    def test_pkce_failure_does_not_consume_code(self, auth_client):
        application = _create_application(auth_client)
        verifier, challenge = _pkce_pair()
        approved = _approve(auth_client, application, code_challenge=challenge, code_challenge_method="S256")
        wrong = _exchange(application, approved["code"], verifier="wrong-verifier")
        assert wrong.status_code == 400
        assert wrong.data["data"]["error"] == "invalid_grant"
        ok = _exchange(application, approved["code"], verifier=verifier)
        assert ok.data["code"] == 1000, ok.data

    def test_lost_race_is_rejected(self, auth_client, monkeypatch):
        """并发换码：对手已抢先消费（原子消费返回 None）→ 本次一律 invalid_grant。"""
        application = _create_application(auth_client)
        approved = _approve(auth_client, application)
        monkeypatch.setattr("open_platform.services.open_oauth.consume_authorize_code", lambda code: None)
        resp = _exchange(application, approved["code"])
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_grant"

    def test_consumed_payload_must_match_validated_binding(self, auth_client, monkeypatch):
        """消费后复核：原子消费拿到的载荷与校验过的绑定不一致 → 拒绝（不按篡改值签发）。"""
        application = _create_application(auth_client)
        approved = _approve(auth_client, application)
        monkeypatch.setattr(
            "open_platform.services.open_oauth.consume_authorize_code",
            lambda code: {"application_pk": "tampered-app", "redirect_uri": CALLBACK, "user_pk": 1},
        )
        resp = _exchange(application, approved["code"])
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_grant"

    def test_concurrent_consume_single_winner(self, superuser):
        """并发单胜者：同一授权码被 8 个并发消费者争抢，只有一个拿到载荷。"""
        import threading

        from open_platform.services.open_oauth import consume_authorize_code, issue_authorize_code

        class _StubApplication:
            pk = "144b0b32-2fd8-4a3d-9f3d-52f3a1b9a1c0"

        code = issue_authorize_code(superuser, _StubApplication(), CALLBACK, [], "", "S256")
        winners: list[str] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def consume() -> None:
            barrier.wait()
            payload = consume_authorize_code(code)
            if payload is not None:
                with lock:
                    winners.append(payload["redirect_uri"])

        threads = [threading.Thread(target=consume) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert winners == [CALLBACK]


class TestApproveRequestContract:
    """同意动作仅接受 JSON 请求体：拦截跨站表单 POST 借 Cookie 冒用登录态授权。"""

    def _approve_payload(self, application):
        payload = _authorize_params(application)
        payload["approved"] = True
        return payload

    def test_approve_rejects_urlencoded_form_post(self, auth_client):
        """HTML 表单跨站提交的典型形态（urlencoded）被拒，且不产生授权审计。"""
        application = _create_application(auth_client)
        payload = self._approve_payload(application)
        body = urlencode({k: ("true" if v is True else v) for k, v in payload.items()})
        resp = auth_client.post(f"{OAUTH_URL}/approve", body, content_type="application/x-www-form-urlencoded")
        assert resp.status_code == 403, resp.data
        assert resp.data["data"]["error"] == "invalid_request"
        assert not OperationLog.objects.filter(module="OAuth", response_result="approved").exists()

    def test_approve_rejects_text_plain_json_smuggle(self, auth_client):
        """text/plain 伪装 JSON 的免预检跨站请求同样被拒。"""
        application = _create_application(auth_client)
        resp = auth_client.post(
            f"{OAUTH_URL}/approve", json.dumps(self._approve_payload(application)), content_type="text/plain"
        )
        assert resp.status_code == 403, resp.data
        assert resp.data["data"]["error"] == "invalid_request"

    def test_approve_rejects_multipart_form_post(self, auth_client):
        """multipart 表单（HTML 表单 enctype 可产生）与 urlencoded 同口径拒绝。"""
        application = _create_application(auth_client)
        resp = auth_client.post(f"{OAUTH_URL}/approve", self._approve_payload(application))
        assert resp.status_code == 403, resp.data
        assert resp.data["data"]["error"] == "invalid_request"
        assert not OperationLog.objects.filter(module="OAuth", response_result="approved").exists()

    def test_approve_accepts_json_with_charset(self, auth_client):
        """带 charset 参数的 JSON 仍按 JSON 放行（部分客户端会附加编码参数）。"""
        application = _create_application(auth_client)
        resp = auth_client.post(
            f"{OAUTH_URL}/approve",
            json.dumps(self._approve_payload(application)),
            content_type="application/json; charset=utf-8",
        )
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["code"], resp.data
        assert OperationLog.objects.filter(module="OAuth", response_result="approved").exists()


class TestRefreshAndRevoke:
    def _issue(self, auth_client):
        application = _create_application(auth_client)
        approved = _approve(auth_client, application)
        return application, _exchange(application, approved["code"]).data["data"]

    def test_refresh_rotates_tokens(self, auth_client):
        application, issued = self._issue(auth_client)
        old_refresh = issued["refresh_token"]
        old_access = issued["access_token"]
        resp = APIClient().post(
            f"{OAUTH_URL}/token",
            {
                "grant_type": "refresh_token",
                "client_id": application["client_id"],
                "client_secret": application["client_secret"],
                "refresh_token": old_refresh,
            },
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data
        new_payload = resp.data["data"]
        assert new_payload["refresh_token"] != old_refresh
        # 旧 refresh 与旧 access 同时失效（一次性轮换）
        assert _pat_client(old_access).get(USER_URL).status_code == 401
        reuse = APIClient().post(
            f"{OAUTH_URL}/token",
            {
                "grant_type": "refresh_token",
                "client_id": application["client_id"],
                "client_secret": application["client_secret"],
                "refresh_token": old_refresh,
            },
            format="json",
        )
        assert reuse.status_code == 400
        assert _pat_client(new_payload["access_token"]).get(USER_URL).status_code == 200

    def test_revoke_refresh_disables_access(self, auth_client):
        application, issued = self._issue(auth_client)
        resp = APIClient().post(
            f"{OAUTH_URL}/revoke",
            {
                "client_id": application["client_id"],
                "client_secret": application["client_secret"],
                "token": issued["refresh_token"],
            },
            format="json",
        )
        assert resp.data["data"]["revoked"] is True
        assert _pat_client(issued["access_token"]).get(USER_URL).status_code == 401
        assert OAuthRefreshToken.objects.filter(is_revoked=True).count() == 1

    def test_revoke_unknown_token_returns_ok(self, auth_client):
        application = _create_application(auth_client)
        resp = APIClient().post(
            f"{OAUTH_URL}/revoke",
            {
                "client_id": application["client_id"],
                "client_secret": application["client_secret"],
                "token": "aort_unknown",
            },
            format="json",
        )
        assert resp.data["code"] == 1000
        assert resp.data["data"]["revoked"] is False

    def _refresh(self, application, raw_refresh):
        return APIClient().post(
            f"{OAUTH_URL}/token",
            {
                "grant_type": "refresh_token",
                "client_id": application["client_id"],
                "client_secret": application["client_secret"],
                "refresh_token": raw_refresh,
            },
            format="json",
        )

    def test_refresh_keeps_legacy_unanchored_app_scopes(self, auth_client):
        """历史未锚定应用 scope：轮换按锚定形态比对，续签范围不丢（不落成空 scope）。"""
        application = _create_application(auth_client, scopes=["api/identity/user"])
        issued = _exchange(application, _approve(auth_client, application)["code"]).data["data"]
        # 模拟历史数据：库内 scope 是未锚定的可读形态（绕过序列化器写入）
        ApiApplication.objects.filter(pk=application["pk"]).update(scopes=["api/identity/user"])
        resp = self._refresh(application, issued["refresh_token"])
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["scope"] == ["^(?:/api/identity/user)(/.*)?$"]

    def test_refresh_fails_closed_when_scope_intersection_empty(self, auth_client):
        """应用 scope 已完全不含原授权范围：不得续签——空 scope 的语义是「不限」。"""
        application = _create_application(auth_client, scopes=["api/identity/user"])
        issued = _exchange(application, _approve(auth_client, application)["code"]).data["data"]
        ApiApplication.objects.filter(pk=application["pk"]).update(scopes=["^(?:/api/identity/dept)(/.*)?$"])
        count_before = PersonalAccessToken.objects.count()
        resp = self._refresh(application, issued["refresh_token"])
        assert resp.status_code == 400
        assert resp.data["data"]["error"] == "invalid_grant"
        assert PersonalAccessToken.objects.count() == count_before


class TestGrantEnforcementOnOAuthToken:
    def test_oauth_access_respects_application_grants(self, auth_client, menu_factory):
        """红线：OAuth 凭证不绕过四级授权（应用有规则时同样白名单）。"""
        from system.models.field import ModelLabelField

        model_label = ModelLabelField.objects.create(name="identity.userinfo", label="用户信息")
        menu = menu_factory("list:SystemUser", path="api/identity/user$", method="GET")
        menu.model.add(model_label)

        application = _create_application(auth_client)
        put = auth_client.put(
            f"{APPS_URL}/{application['pk']}/grants",
            {"grants": [{"model": "identity.userinfo", "actions": ["list"]}]},
            format="json",
        )
        assert put.data["code"] == 1000
        approved = _approve(auth_client, application)
        issued = _exchange(application, approved["code"]).data["data"]
        client = _pat_client(issued["access_token"])
        assert client.get(USER_URL).status_code == 200
        assert client.get("/api/identity/dept").status_code == 403


class TestMalformedRequestBody:
    """非对象 JSON 请求体按「缺参数」处理（401/400），不得因 .get 抛 500。

    token / revoke 是匿名可达端点：畸形请求体是可被任意人触发的输入面。
    """

    def test_token_rejects_non_object_body(self):
        resp = APIClient().post(f"{OAUTH_URL}/token", [1, 2], format="json")
        assert resp.status_code == 401
        assert resp.data["data"]["error"] == "invalid_client"

    def test_revoke_rejects_non_object_body(self):
        resp = APIClient().post(f"{OAUTH_URL}/revoke", "garbage", format="json")
        assert resp.status_code == 401
        assert resp.data["data"]["error"] == "invalid_client"

    def test_approve_rejects_non_object_body(self, auth_client):
        resp = auth_client.post(f"{OAUTH_URL}/approve", [{"approved": True}], format="json")
        assert resp.status_code == 401
        assert resp.data["data"]["error"] == "invalid_client"


class TestOAuthClientThrottle:
    """token/revoke 端点 client 维度专用限流（IP 维度全局匿名档之上叠加）。

    桶按请求体 client_id 划分；凭据错误（401）与限流（429 + 业务码 999）可区分。
    """

    @staticmethod
    def _patch_rate(monkeypatch, rate):
        from django.conf import settings as dj_settings

        monkeypatch.setitem(dj_settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "oauth_client", rate)

    def test_token_endpoint_throttled_per_client(self, monkeypatch):
        self._patch_rate(monkeypatch, "2/m")
        client = APIClient()
        payload = {"client_id": "app_oauth_thr_a", "client_secret": "wrong", "grant_type": "authorization_code"}
        assert client.post(f"{OAUTH_URL}/token", payload, format="json").status_code == 401
        assert client.post(f"{OAUTH_URL}/token", payload, format="json").status_code == 401
        blocked = client.post(f"{OAUTH_URL}/token", payload, format="json")
        assert blocked.status_code == 429
        assert blocked.data["code"] == 999

    def test_revoke_endpoint_throttled_per_client(self, monkeypatch):
        self._patch_rate(monkeypatch, "1/m")
        client = APIClient()
        payload = {"client_id": "app_oauth_thr_r", "client_secret": "wrong", "token": "aort_x"}
        assert client.post(f"{OAUTH_URL}/revoke", payload, format="json").status_code == 401
        assert client.post(f"{OAUTH_URL}/revoke", payload, format="json").status_code == 429
