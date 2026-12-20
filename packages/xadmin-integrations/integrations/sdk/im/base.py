#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""IM 客户端基类：token 缓存、响应判定、http 注入的公共件。"""

import hashlib
from typing import Any
from urllib.parse import urlencode

from django.core.cache import cache

from common.utils import get_logger

logger = get_logger(__name__)

# token 提前失效秒数（三家有效期均为 2 小时量级）
TOKEN_TTL_SLACK = 120


class ImSdkError(Exception):
    """渠道发送失败（含渠道侧拒绝）。message 面向日志，不直接回显给终端用户。"""

    def __init__(self, message: str, code: Any = None) -> None:
        self.code = code
        super().__init__(message)


class BaseImClient:
    """凭据由调用方注入（settings 读出的三元组 dict），便于测试与多实例。"""

    token_url = ""
    token_ttl = 7200
    # 缓存 key 前缀（子类覆盖，如 "im_dingtalk_token_"）
    token_cache_prefix = ""
    # 渠道判定「token 无效/过期」的业务码（子类覆盖）：命中即清缓存，否则失效 token
    # 会一直复用到 TTL 结束（重置密钥后该渠道连续失败到缓存过期）
    token_invalid_codes: frozenset[Any] = frozenset()

    def __init__(self, credentials: dict[str, Any] | None = None, http_client: Any = None) -> None:
        # 凭据留存实例：token 缓存 key 由凭据摘要派生（改密即换 key，不沿用旧 token）
        self.credentials = credentials or {}
        self.http = http_client

    # ---------------------------------------------------------------- http

    def _client(self) -> Any:
        if self.http is None:
            import requests

            self.http = requests
        return self.http

    def _get_json(self, url: str, params: Any = None, headers: Any = None, timeout: int = 10) -> Any:
        try:
            response = self._client().get(url, params=params or {}, headers=headers or {}, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 http 客户端可注入，请求异常类型不固定
            # 不拼接原始异常文本：requests 的异常常带完整 URL（钉钉/企微 token 在 query 中）
            raise ImSdkError(f"request failed: {type(exc).__name__}") from exc
        return self._decode(response, url)

    def _post_json(self, url: str, body: Any, params: Any = None, headers: Any = None, timeout: int = 10) -> Any:
        try:
            response = self._client().post(url, json=body, params=params or {}, headers=headers or {}, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 http 客户端可注入，请求异常类型不固定
            raise ImSdkError(f"request failed: {type(exc).__name__}") from exc
        return self._decode(response, url)

    def _decode(self, response: Any, url: str) -> Any:
        """解码响应体并判定结果：HTTP 非 2xx 与「非 JSON 响应」都按渠道失败。

        渠道网关错误（5xx 页面、限流 HTML）通常不带 errcode/code，只靠 ``_check``
        会被当成成功，表现为「消息没发出但无异常」。注入的 http 桩可能不带
        status_code，缺省按 200 处理。
        """
        status = getattr(response, "status_code", 200)
        try:
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 响应体不是 JSON（网关页面等）
            raise ImSdkError(f"response is not json: {type(exc).__name__} (status={status})") from exc
        if status >= 400:
            action = url.rsplit("/", 1)[-1].split("?")[0]
            raise ImSdkError(f"http {status} from {action}")
        return self._check(payload, url) if isinstance(payload, dict) else {}

    def _post_query(self, url: str, params: Any, timeout: int = 10) -> Any:
        """钉钉旧版 oapi 风格：access_token 走 query string 的 POST。"""
        return self._post_json(f"{url}?{urlencode(params)}", {}, timeout=timeout)

    def _check(self, payload: Any, url: str) -> Any:
        """渠道侧错误判定：子类按各家语义覆盖（返回 payload 或抛 ImSdkError）。"""
        return payload

    # ---------------------------------------------------------------- token

    def _credentials_digest(self, credentials: dict[str, Any]) -> str:
        """凭据摘要（键排序 + 带键名）：与 dict 构造顺序解耦，不同渠道/不同凭据互不命中。"""
        raw = ":".join(f"{key}={value or ''}" for key, value in sorted((credentials or {}).items()))
        return hashlib.sha256(raw.encode()).hexdigest()[:32]

    def _cached_token(self) -> str:
        """租户 token（按实例凭据缓存）：凭据变化自动换 key，避免用旧 token 掩盖配置错误。"""
        cache_key = self.token_cache_prefix + self._credentials_digest(self.credentials)
        token = cache.get(cache_key)
        if token:
            return str(token)
        token = self._fetch_token(self.credentials)
        cache.set(cache_key, token, max(self.token_ttl - TOKEN_TTL_SLACK, 60))
        return token

    def _fetch_token(self, credentials: dict[str, Any]) -> str:
        raise NotImplementedError

    def _discard_token_if_rejected(self, code: Any) -> None:
        """渠道业务码命中「token 无效」集合时清缓存，下次调用重新获取。"""
        if code in self.token_invalid_codes:
            cache.delete(self.token_cache_prefix + self._credentials_digest(self.credentials))

    def _apply_token_ttl(self, payload: dict[str, Any], *keys: str) -> None:
        """供应商下发的 token 有效期优先（秒），缺省回落类属性保守假设。

        异常值（非正数 / 超过一天——疑似毫秒单位错位）同样回落默认，避免把
        错误单位当秒缓存出长命过期 token；各家键名不同（wecom=expires_in、
        feishu=expire、dingtalk 新旧版 expires_in/expireIn），由子类传入候选键。
        """
        for key in keys:
            value = payload.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, int) and 0 < value <= 86400:
                self.token_ttl = value
                return
            if isinstance(value, str) and value.isdigit() and 0 < int(value) <= 86400:
                self.token_ttl = int(value)
                return

    # ------------------------------------------------------------ 发送

    def send_text(self, accounts: Any, content: Any) -> None:
        raise NotImplementedError
