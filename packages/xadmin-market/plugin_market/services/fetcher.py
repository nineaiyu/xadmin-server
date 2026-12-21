#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场有界 HTTP 客户端（SSRF 防护 / 大小上限 / 重定向逐跳复验 / 流式写盘）.

安全约束：

- 仅允许 ``http`` / ``https``，禁止 userinfo；主机解析后逐个地址校验，默认拒绝回环 /
  私网 / 链路本地 / 保留等非公网地址，源显式开启 ``allow_private_network`` 才放行；
- 重定向手动跟随（最多 3 跳），每一跳都重新做 URL / 私网 / 主机白名单校验；
- 索引体积默认 ≤ 2 MiB（``XADMIN_PLUGIN_MARKET_INDEX_MAX_BYTES``），归档默认 ≤ 20 MiB
  （``XADMIN_PLUGIN_UPLOAD_MAX_BYTES`` 同名 env），流式读取并同时计算 sha256；
- 下载主机必须命中允许集合（源 host + 源配置 ``allowed_hosts`` + 固定 GitHub 资产主机）；
- 可注入 ``session`` / ``resolver`` 便于单测，测试不依赖真实网络。

异常均携带问题码：网络 / HTTP 错误 / 限流为 ``XADM-PKG-440``，拒绝下载（非法 URL /
私网拦截 / 主机不在白名单 / 重定向超限 / 体积超限）为 ``XADM-PKG-444``。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import socket
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from .errors import CODE_DOWNLOAD_REJECTED, CODE_INDEX_INVALID, CODE_SOURCE_UNREACHABLE, PluginMarketError

INDEX_MAX_BYTES_ENV = "XADMIN_PLUGIN_MARKET_INDEX_MAX_BYTES"
INDEX_MAX_BYTES_DEFAULT = 2 * 1024 * 1024
ARCHIVE_MAX_BYTES_ENV = "XADMIN_PLUGIN_UPLOAD_MAX_BYTES"
ARCHIVE_MAX_BYTES_DEFAULT = 20 * 1024 * 1024
DEFAULT_TIMEOUT = (10.0, 30.0)
MAX_REDIRECTS = 3
CHUNK_SIZE = 64 * 1024
DEFAULT_USER_AGENT = "xadmin-plugin-market/1.0"
GITHUB_ASSET_HOSTS = frozenset({"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ALLOWED_SCHEMES = frozenset({"http", "https"})

__all__ = [
    "ARCHIVE_MAX_BYTES_DEFAULT",
    "ARCHIVE_MAX_BYTES_ENV",
    "DEFAULT_TIMEOUT",
    "FetchError",
    "FetchResult",
    "Fetcher",
    "GITHUB_ASSET_HOSTS",
    "INDEX_MAX_BYTES_DEFAULT",
    "INDEX_MAX_BYTES_ENV",
    "MAX_REDIRECTS",
    "allowed_hosts_for_source",
    "archive_max_bytes",
    "host_allowed",
    "index_max_bytes",
    "is_private_address",
    "validate_url",
]


class FetchError(PluginMarketError):
    """有界 HTTP 获取失败（问题码 440 / 444 / 441）。"""


def _rejected(message: str) -> FetchError:
    return FetchError(CODE_DOWNLOAD_REJECTED, message)


def _unreachable(message: str) -> FetchError:
    return FetchError(CODE_SOURCE_UNREACHABLE, message)


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return default


def index_max_bytes() -> int:
    """索引响应体上限（字节，env 可覆盖）。"""

    return _env_positive_int(INDEX_MAX_BYTES_ENV, INDEX_MAX_BYTES_DEFAULT)


def archive_max_bytes() -> int:
    """归档下载体积上限（字节，与上传上限共用同名 env，默认 20 MiB）。"""

    return _env_positive_int(ARCHIVE_MAX_BYTES_ENV, ARCHIVE_MAX_BYTES_DEFAULT)


def normalize_host(value: str) -> str:
    return str(value or "").strip().lower().rstrip(".")


def host_allowed(host: str, allowed_hosts: Iterable[str] | None) -> bool:
    """主机是否命中允许集合（精确匹配，忽略大小写与尾点）。"""

    target = normalize_host(host)
    if not target:
        return False
    return any(target == normalize_host(str(item or "")) for item in (allowed_hosts or ()) if str(item or "").strip())


def allowed_hosts_for_source(source: Any) -> set[str]:
    """源允许的下载主机集合：固定 GitHub 资产主机 + 源 URL host + 源配置 ``allowed_hosts``."""

    hosts: set[str] = set(GITHUB_ASSET_HOSTS)
    url = str(getattr(source, "url", "") or "").strip()
    if url:
        host = urlsplit(url).hostname
        if host:
            hosts.add(normalize_host(host))
    config = getattr(source, "config", None)
    if isinstance(config, Mapping):
        raw = config.get("allowed_hosts")
        if isinstance(raw, (list, tuple)):
            for item in raw:
                text = normalize_host(str(item or ""))
                if text:
                    hosts.add(text)
    return hosts


def is_private_address(raw: str) -> bool:
    """IP 是否属于回环 / 私网 / 链路本地 / 保留 / 组播等非公网地址（无法解析按危险处理）。"""

    try:
        address = ipaddress.ip_address(str(raw).strip())
    except ValueError:
        return True
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return bool(
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _resolve_addresses(host: str, port: int, resolver: Any = None) -> list[str]:
    lookup = resolver or socket.getaddrinfo
    try:
        infos = lookup(host, port, 0, socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError) as exc:
        raise _unreachable(f"插件源域名解析失败：{host}（{exc}）") from exc
    addresses: list[str] = []
    for info in infos or ():
        try:
            addresses.append(str(info[4][0]))
        except (IndexError, TypeError):
            continue
    if not addresses:
        raise _unreachable(f"插件源域名解析失败：{host}")
    return addresses


def validate_url(url: Any, *, allow_private_network: bool = False, resolver: Any = None) -> str:
    """校验目标 URL：协议 / userinfo / 主机解析与地址安全（不通过抛 444 / 440）。"""

    if not isinstance(url, str) or not url.strip():
        raise _rejected("目标 URL 不能为空")
    text = url.strip()
    if len(text) > 2048:
        raise _rejected("目标 URL 超过长度上限")
    if any(ch.isspace() for ch in text):
        raise _rejected("目标 URL 含空白字符")
    parts = urlsplit(text)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise _rejected(f"仅支持 http/https 协议：{parts.scheme or '空'}")
    host = normalize_host(parts.hostname or "")
    if not host:
        raise _rejected("目标 URL 缺少主机名")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise _rejected("目标 URL 不允许携带 userinfo")
    try:
        port = parts.port
    except ValueError as exc:
        raise _rejected(f"目标 URL 端口非法：{exc}") from exc
    default_port = 443 if parts.scheme.lower() == "https" else 80
    literal = None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [host]
    else:
        addresses = _resolve_addresses(host, port or default_port, resolver)
    if not allow_private_network and any(is_private_address(item) for item in addresses):
        raise _rejected(f"目标地址为内网或回环地址，已拒绝：{host}")
    return text


@dataclass
class FetchResult:
    """一次 HTTP 获取结果（流式下载时 ``data`` 为空，只带 sha256 / size / headers）。"""

    status_code: int
    data: bytes = b""
    sha256: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    not_modified: bool = False
    size: int = 0

    @property
    def etag(self) -> str:
        return str(self.headers.get("etag") or "")

    @property
    def last_modified(self) -> str:
        return str(self.headers.get("last-modified") or "")


class Fetcher:
    """可注入 session / resolver 的有界 HTTP 获取器（默认懒创建 ``requests.Session``）。"""

    def __init__(
        self,
        session: Any = None,
        *,
        timeout: tuple[float, float] = DEFAULT_TIMEOUT,
        resolver: Any = None,
    ) -> None:
        self._session = session
        self._timeout = timeout
        self._resolver = resolver

    def _session_obj(self) -> Any:
        if self._session is None:
            import requests

            session = requests.Session()
            session.headers.update({"User-Agent": DEFAULT_USER_AGENT})
            self._session = session
        return self._session

    @staticmethod
    def _status(response: Any) -> int:
        try:
            return int(getattr(response, "status_code", 0) or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _headers_dict(response: Any) -> dict[str, str]:
        raw = getattr(response, "headers", None) or {}
        items = getattr(raw, "items", None)
        if not callable(items):
            return {}
        return {str(key).lower(): str(value) for key, value in items()}

    @staticmethod
    def _close(response: Any) -> None:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 关闭响应失败不影响结果
                pass

    @staticmethod
    def _iter_chunks(response: Any) -> Iterable[bytes]:
        iterator = getattr(response, "iter_content", None)
        if callable(iterator):
            for chunk in iterator(chunk_size=CHUNK_SIZE):
                if chunk:
                    yield bytes(chunk)
            return
        content = getattr(response, "content", b"")
        if isinstance(content, bytes) and content:
            yield content

    @staticmethod
    def _rate_limit_message(status: int, headers: dict[str, str]) -> str:
        reset = str(headers.get("x-ratelimit-reset") or "").strip()
        hint = f"，重置时间戳 {reset}" if reset.isdigit() else ""
        return f"插件源限流或拒绝访问（HTTP {status}{hint}）"

    def _open(
        self,
        url: str,
        *,
        allow_private_network: bool,
        allowed_hosts: Iterable[str] | None,
        headers: Mapping[str, str] | None,
        stream: bool,
        etag: str = "",
        last_modified: str = "",
    ) -> tuple[Any | None, dict[str, str], str]:
        """打开响应（手动跟随重定向且逐跳复验）；304 返回 ``(None, headers, url)``。"""

        current = str(url or "")
        request_headers: dict[str, str] = {"User-Agent": DEFAULT_USER_AGENT}
        request_headers.update({str(key): str(value) for key, value in (headers or {}).items()})
        if etag:
            request_headers["If-None-Match"] = etag
        if last_modified:
            request_headers["If-Modified-Since"] = last_modified
        session = self._session_obj()
        for hop in range(MAX_REDIRECTS + 1):
            validate_url(current, allow_private_network=allow_private_network, resolver=self._resolver)
            if allowed_hosts is not None:
                host = urlsplit(current).hostname or ""
                if not host_allowed(host, allowed_hosts):
                    raise _rejected(f"下载主机不在白名单：{host}")
            try:
                response = session.get(
                    current,
                    headers=request_headers,
                    timeout=self._timeout,
                    stream=stream,
                    allow_redirects=False,
                )
            except FetchError:
                raise
            except Exception as exc:  # noqa: BLE001 网络异常统一转 440
                raise _unreachable(f"请求插件源失败：{exc}") from exc
            status = self._status(response)
            response_headers = self._headers_dict(response)
            if status in REDIRECT_STATUSES:
                location = response_headers.get("location", "").strip()
                self._close(response)
                if not location:
                    raise _rejected("重定向缺少 Location")
                if hop >= MAX_REDIRECTS:
                    raise _rejected(f"重定向次数超过上限 {MAX_REDIRECTS}")
                current = urljoin(current, location)
                continue
            if status == 304:
                self._close(response)
                return None, response_headers, current
            if status in (403, 429):
                self._close(response)
                raise _unreachable(self._rate_limit_message(status, response_headers))
            if status < 200 or status >= 300:
                self._close(response)
                raise _unreachable(f"插件源返回 HTTP {status}")
            return response, response_headers, current
        raise _rejected(f"重定向次数超过上限 {MAX_REDIRECTS}")

    def get_bytes(
        self,
        url: str,
        *,
        allow_private_network: bool = False,
        allowed_hosts: Iterable[str] | None = None,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
        etag: str = "",
        last_modified: str = "",
    ) -> FetchResult:
        """获取响应字节（体积受限并计 sha256；支持 ETag / Last-Modified 条件请求）。"""

        limit = int(max_bytes) if max_bytes else index_max_bytes()
        response, response_headers, _final_url = self._open(
            url,
            allow_private_network=allow_private_network,
            allowed_hosts=allowed_hosts,
            headers=headers,
            stream=True,
            etag=etag,
            last_modified=last_modified,
        )
        if response is None:
            return FetchResult(status_code=304, headers=response_headers, not_modified=True)
        status = self._status(response)
        declared = str(response_headers.get("content-length") or "").strip()
        if declared.isdigit() and int(declared) > limit:
            self._close(response)
            raise _rejected(f"响应体积超过上限 {limit} 字节")
        hasher = hashlib.sha256()
        chunks: list[bytes] = []
        total = 0
        try:
            for chunk in self._iter_chunks(response):
                total += len(chunk)
                if total > limit:
                    raise _rejected(f"响应体积超过上限 {limit} 字节")
                hasher.update(chunk)
                chunks.append(chunk)
        finally:
            self._close(response)
        return FetchResult(
            status_code=status,
            data=b"".join(chunks),
            sha256=hasher.hexdigest(),
            headers=response_headers,
            size=total,
        )

    def get_json(
        self,
        url: str,
        *,
        allow_private_network: bool = False,
        allowed_hosts: Iterable[str] | None = None,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
        etag: str = "",
        last_modified: str = "",
        parse_error_code: str = CODE_SOURCE_UNREACHABLE,
    ) -> tuple[Any, FetchResult]:
        """获取并解析 JSON；304 返回 ``(None, result)``，坏 JSON 按 ``parse_error_code`` 抛出。"""

        result = self.get_bytes(
            url,
            allow_private_network=allow_private_network,
            allowed_hosts=allowed_hosts,
            headers=headers,
            max_bytes=max_bytes,
            etag=etag,
            last_modified=last_modified,
        )
        if result.not_modified:
            return None, result
        try:
            payload = json.loads(result.data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            code = parse_error_code or CODE_INDEX_INVALID
            raise FetchError(code, f"插件源响应不是合法 JSON：{exc}") from exc
        return payload, result

    def download(
        self,
        url: str,
        target: str | Path,
        *,
        allow_private_network: bool = False,
        allowed_hosts: Iterable[str] | None = None,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> FetchResult:
        """流式下载到 ``target``（超限 / 非 2xx / 空文件均失败并清理半成品），返回 sha256。"""

        limit = int(max_bytes) if max_bytes else archive_max_bytes()
        response, response_headers, _final_url = self._open(
            url,
            allow_private_network=allow_private_network,
            allowed_hosts=allowed_hosts,
            headers=headers,
            stream=True,
        )
        if response is None:
            raise _unreachable("下载返回 304（未取得归档内容）")
        status = self._status(response)
        target_path = Path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        declared = str(response_headers.get("content-length") or "").strip()
        if declared.isdigit() and int(declared) > limit:
            self._close(response)
            raise _rejected(f"归档体积超过上限 {limit} 字节")
        hasher = hashlib.sha256()
        total = 0
        try:
            with target_path.open("wb") as handle:
                for chunk in self._iter_chunks(response):
                    total += len(chunk)
                    if total > limit:
                        raise _rejected(f"归档体积超过上限 {limit} 字节")
                    handle.write(chunk)
                    hasher.update(chunk)
        except BaseException:
            target_path.unlink(missing_ok=True)
            raise
        finally:
            self._close(response)
        if total == 0:
            target_path.unlink(missing_ok=True)
            raise _unreachable("下载结果为空归档")
        return FetchResult(
            status_code=status,
            sha256=hasher.hexdigest(),
            headers=response_headers,
            size=total,
        )
