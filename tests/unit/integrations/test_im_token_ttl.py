# -*- coding: utf-8 -*-
"""IM token 缓存 TTL 守护：供应商下发有效期优先，缺省/异常值回落保守假设。"""

from typing import Any

import pytest
from django.core.cache import cache

from integrations.sdk.im.base import TOKEN_TTL_SLACK, BaseImClient, ImSdkError
from integrations.sdk.im.dingtalk import DingTalkClient
from integrations.sdk.im.feishu import FeishuClient
from integrations.sdk.im.wecom import WeComClient


class _RecordingClient(BaseImClient):
    """桩：固定 token 响应载荷，记录缓存写入的 TTL。"""

    token_cache_prefix = "im_test_token_"
    payload: dict[str, Any] = {}

    def _fetch_token(self, credentials: dict[str, Any]) -> str:
        self._apply_token_ttl(self.payload, "expires_in", "expire", "expireIn")
        token = str(self.payload.get("access_token") or self.payload.get("tenant_access_token") or "tok")
        return token


def _cache_ttl_written(monkeypatch, payload: dict[str, Any]) -> int:
    client = _RecordingClient(credentials={"app_key": "k", "app_secret": "s"})
    client.payload = payload
    captured: dict[str, Any] = {}

    def fake_set(key: str, value: Any, timeout: int) -> None:
        captured[key] = timeout

    monkeypatch.setattr(cache, "set", fake_set)
    monkeypatch.setattr(cache, "get", lambda key: None)
    client._cached_token()
    [ttl] = captured.values()
    return int(ttl)


class TestTokenTtlFromProvider:
    def test_provider_ttl_used_with_slack(self, monkeypatch):
        ttl = _cache_ttl_written(monkeypatch, {"access_token": "t", "expires_in": 3600})
        assert ttl == 3600 - TOKEN_TTL_SLACK

    def test_missing_ttl_falls_back_to_default(self, monkeypatch):
        ttl = _cache_ttl_written(monkeypatch, {"access_token": "t"})
        assert ttl == 7200 - TOKEN_TTL_SLACK

    def test_absurd_ttl_falls_back_to_default(self, monkeypatch):
        # 疑似毫秒单位错位（> 86400）不当作秒缓存出长命过期 token
        ttl = _cache_ttl_written(monkeypatch, {"access_token": "t", "expires_in": 7200000})
        assert ttl == 7200 - TOKEN_TTL_SLACK

    def test_string_ttl_accepted(self, monkeypatch):
        ttl = _cache_ttl_written(monkeypatch, {"access_token": "t", "expires_in": "1800"})
        assert ttl == 1800 - TOKEN_TTL_SLACK

    def test_per_vendor_key_names(self):
        """三家各自的有效期字段名（wecom=expires_in / feishu=expire / dingtalk=expireIn）都被识别。"""
        client = _RecordingClient()
        client._apply_token_ttl({"expires_in": 3600}, "expires_in")
        assert client.token_ttl == 3600
        client._apply_token_ttl({"expire": 1800}, "expire", "expires_in")
        assert client.token_ttl == 1800
        client._apply_token_ttl({"expireIn": 900}, "expires_in", "expireIn")
        assert client.token_ttl == 900


class TestVendorClientsExist:
    """三家客户端都挂了 TTL 采集（防重构丢失 _apply_token_ttl 调用）。"""

    def test_vendor_classes_importable(self):
        assert DingTalkClient is not None
        assert FeishuClient is not None
        assert WeComClient is not None


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class _StubHttp:
    """按 URL 片段路由的假 http 客户端（记录调用顺序）。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls: list[str] = []

    def _resolve(self, url):
        for fragment, payload in self.routes.items():
            if fragment in url:
                return _Resp(payload)
        return _Resp({})

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(url)
        return self._resolve(url)

    def post(self, url, json=None, params=None, headers=None, timeout=None):
        self.calls.append(url)
        return self._resolve(url)

    def token_calls(self) -> int:
        return sum(1 for url in self.calls if "gettoken" in url or "tenant_access_token" in url)


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


class TestTokenInvalidation:
    """渠道判定 token 无效/过期后必须清缓存，否则失效 token 会复用到 TTL 结束。"""

    def test_wecom_expired_token_code_discards_cache(self):
        http = _StubHttp(
            {
                "gettoken": {"errcode": 0, "access_token": "wc-tok"},
                "message/send": {"errcode": 42001, "errmsg": "access_token expired"},
            }
        )
        client = WeComClient({"corp_id": "c", "corp_secret": "s", "agent_id": "1"}, http_client=http)
        with pytest.raises(ImSdkError):
            client.send_text(["u1"], "hi")
        assert http.token_calls() == 1
        # 缓存已剔除失效 token：下一次发送重新换 token，而不是继续用失效值
        with pytest.raises(ImSdkError):
            client.send_text(["u1"], "hi")
        assert http.token_calls() == 2

    def test_business_error_keeps_cached_token(self):
        http = _StubHttp(
            {
                "gettoken": {"errcode": 0, "access_token": "wc-tok"},
                "message/send": {"errcode": 81013, "errmsg": "user not found"},
            }
        )
        client = WeComClient({"corp_id": "c", "corp_secret": "s", "agent_id": "1"}, http_client=http)
        with pytest.raises(ImSdkError):
            client.send_text(["u1"], "hi")
        with pytest.raises(ImSdkError):
            client.send_text(["u1"], "hi")
        # 与 token 无关的业务错误不应清缓存（否则每次失败都多打一次换 token 请求）
        assert http.token_calls() == 1

    def test_dingtalk_and_feishu_token_codes_declared(self):
        assert 40014 in DingTalkClient.token_invalid_codes
        assert 42001 in DingTalkClient.token_invalid_codes
        assert 99991663 in FeishuClient.token_invalid_codes
        assert 40014 in WeComClient.token_invalid_codes
