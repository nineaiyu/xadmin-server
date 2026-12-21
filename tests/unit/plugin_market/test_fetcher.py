# -*- coding: utf-8 -*-
"""插件市场有界 HTTP 客户端单测（注入假 session / resolver，不依赖真实网络）。"""

from __future__ import annotations

import hashlib
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest
from plugin_market.services import fetcher as fetcher_module
from plugin_market.services.fetcher import (
    ARCHIVE_MAX_BYTES_DEFAULT,
    INDEX_MAX_BYTES_DEFAULT,
    Fetcher,
    FetchError,
    allowed_hosts_for_source,
    archive_max_bytes,
    host_allowed,
    index_max_bytes,
    is_private_address,
    validate_url,
)

PUBLIC_IP = "93.184.216.34"
PRIVATE_IP = "127.0.0.1"


def _resolver(ip: str = PUBLIC_IP):
    def _lookup(host, port, *args, **kwargs):
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]

    return _lookup


class FakeResponse:
    def __init__(self, status_code=200, body=b"", headers=None, chunks=None):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self._chunks = list(chunks) if chunks is not None else ([body] if body else [])
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield from self._chunks

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError(f"unexpected request: {url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class TestValidateUrl:
    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "ftp://example.com/a",
            "file:///etc/passwd",
            "https://user:pass@example.com/a",
            "https://user@example.com/a",
            "https:///no-host",
            "https://example.com:notaport/a",
        ],
    )
    def test_rejects_non_http_userinfo_and_invalid_url(self, bad_url):
        with pytest.raises(FetchError) as exc:
            validate_url(bad_url, resolver=_resolver())
        assert exc.value.code == "XADM-PKG-444"

    def test_private_address_rejected_by_default(self):
        with pytest.raises(FetchError) as exc:
            validate_url("https://internal.example.com/a", resolver=_resolver(PRIVATE_IP))
        assert exc.value.code == "XADM-PKG-444"

    def test_private_address_allowed_when_source_enables_it(self):
        url = validate_url(
            "https://internal.example.com/a",
            allow_private_network=True,
            resolver=_resolver(PRIVATE_IP),
        )
        assert url == "https://internal.example.com/a"

    def test_literal_private_ip_rejected(self):
        with pytest.raises(FetchError) as exc:
            validate_url("http://127.0.0.1:8080/a")
        assert exc.value.code == "XADM-PKG-444"

    def test_dns_failure_maps_to_source_unreachable(self):
        def _broken(host, port, *args, **kwargs):
            raise socket.gaierror("name not resolved")

        with pytest.raises(FetchError) as exc:
            validate_url("https://missing.example.com/a", resolver=_broken)
        assert exc.value.code == "XADM-PKG-440"

    @pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "::1", "not-an-ip"])
    def test_is_private_address_detects_non_public(self, ip):
        assert is_private_address(ip) is True

    def test_is_private_address_allows_public(self):
        assert is_private_address(PUBLIC_IP) is False


class TestHostWhitelist:
    def test_host_allowed_exact_match(self):
        hosts = ["example.com", "Objects.githubusercontent.com"]
        assert host_allowed("example.com", hosts) is True
        assert host_allowed("EXAMPLE.COM.", hosts) is True
        assert host_allowed("evil.example.com", hosts) is False
        assert host_allowed("", hosts) is False

    def test_allowed_hosts_for_source_includes_github_asset_hosts_and_config(self):
        source = SimpleNamespace(
            url="https://index.example.com/index.json",
            config={"allowed_hosts": ["cdn.example.com"]},
        )
        hosts = allowed_hosts_for_source(source)
        assert {"index.example.com", "cdn.example.com", "github.com", "objects.githubusercontent.com"} <= hosts

    def test_download_host_not_in_whitelist_rejected_before_request(self):
        session = FakeSession([FakeResponse(200, b"data")])
        client = Fetcher(session=session, resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://evil.example.com/a.xadminpkg", allowed_hosts={"example.com"})
        assert exc.value.code == "XADM-PKG-444"
        assert session.calls == []


class TestRedirects:
    def test_redirect_followed_and_revalidated(self):
        session = FakeSession(
            [
                FakeResponse(302, headers={"Location": "https://cdn.example.com/a.xadminpkg"}),
                FakeResponse(200, b"payload"),
            ]
        )
        client = Fetcher(session=session, resolver=_resolver())
        result = client.get_bytes(
            "https://example.com/a.xadminpkg",
            allowed_hosts={"example.com", "cdn.example.com"},
        )
        assert result.data == b"payload"
        assert [call[0] for call in session.calls] == [
            "https://example.com/a.xadminpkg",
            "https://cdn.example.com/a.xadminpkg",
        ]

    def test_redirect_to_host_outside_whitelist_rejected(self):
        session = FakeSession([FakeResponse(301, headers={"Location": "https://evil.example.net/a"})])
        client = Fetcher(session=session, resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/a", allowed_hosts={"example.com"})
        assert exc.value.code == "XADM-PKG-444"
        assert len(session.calls) == 1

    def test_too_many_redirects_rejected(self):
        responses = [
            FakeResponse(302, headers={"Location": "https://example.com/next"}),
            FakeResponse(302, headers={"Location": "https://example.com/next"}),
            FakeResponse(302, headers={"Location": "https://example.com/next"}),
            FakeResponse(302, headers={"Location": "https://example.com/next"}),
        ]
        client = Fetcher(session=FakeSession(responses), resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/a")
        assert exc.value.code == "XADM-PKG-444"

    def test_redirect_without_location_rejected(self):
        client = Fetcher(session=FakeSession([FakeResponse(302)]), resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/a")
        assert exc.value.code == "XADM-PKG-444"


class TestLimitsAndDigest:
    def test_index_size_limit_blocks_oversized_body(self):
        session = FakeSession([FakeResponse(200, b"x" * 20)])
        client = Fetcher(session=session, resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/index.json", max_bytes=10)
        assert exc.value.code == "XADM-PKG-444"

    def test_content_length_over_limit_rejected(self):
        session = FakeSession([FakeResponse(200, headers={"Content-Length": "100"}, body=b"")])
        client = Fetcher(session=session, resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/index.json", max_bytes=10)
        assert exc.value.code == "XADM-PKG-444"

    def test_get_bytes_computes_sha256(self):
        body = b"hello-plugin"
        client = Fetcher(session=FakeSession([FakeResponse(200, body)]), resolver=_resolver())
        result = client.get_bytes("https://example.com/a")
        assert result.data == body
        assert result.sha256 == hashlib.sha256(body).hexdigest()
        assert result.size == len(body)

    def test_download_streams_to_file_and_computes_sha256(self, tmp_path: Path):
        body = b"archive-" + b"bytes" * 10
        client = Fetcher(
            session=FakeSession([FakeResponse(200, chunks=[b"archive-", b"bytes" * 10])]), resolver=_resolver()
        )
        target = tmp_path / "nested" / "plugin.xadminpkg"
        result = client.download("https://example.com/plugin.xadminpkg", target)
        assert target.read_bytes() == body
        assert result.sha256 == hashlib.sha256(body).hexdigest()
        assert result.size == len(body)

    def test_download_over_limit_cleans_partial_file(self, tmp_path: Path):
        client = Fetcher(session=FakeSession([FakeResponse(200, chunks=[b"x" * 8, b"y" * 8])]), resolver=_resolver())
        target = tmp_path / "plugin.xadminpkg"
        with pytest.raises(FetchError) as exc:
            client.download("https://example.com/plugin.xadminpkg", target, max_bytes=10)
        assert exc.value.code == "XADM-PKG-444"
        assert not target.exists()

    def test_env_overrides_for_size_limits(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_MARKET_INDEX_MAX_BYTES", "1024")
        monkeypatch.setenv("XADMIN_PLUGIN_UPLOAD_MAX_BYTES", "2048")
        assert index_max_bytes() == 1024
        assert archive_max_bytes() == 2048
        monkeypatch.delenv("XADMIN_PLUGIN_MARKET_INDEX_MAX_BYTES")
        monkeypatch.delenv("XADMIN_PLUGIN_UPLOAD_MAX_BYTES")
        assert index_max_bytes() == INDEX_MAX_BYTES_DEFAULT
        assert archive_max_bytes() == ARCHIVE_MAX_BYTES_DEFAULT


class TestConditionalRequestsAndErrors:
    def test_not_modified_short_circuits_with_etag_headers(self):
        session = FakeSession([FakeResponse(304, headers={"ETag": '"v1"'})])
        client = Fetcher(session=session, resolver=_resolver())
        payload, result = client.get_json(
            "https://example.com/index.json",
            etag='"v1"',
            last_modified="Wed, 21 Oct 2026 07:28:00 GMT",
        )
        assert payload is None
        assert result.not_modified is True
        headers = session.calls[0][1]["headers"]
        assert headers["If-None-Match"] == '"v1"'
        assert headers["If-Modified-Since"] == "Wed, 21 Oct 2026 07:28:00 GMT"

    def test_rate_limit_429_and_403_include_reset_hint(self):
        for status in (403, 429):
            session = FakeSession([FakeResponse(status, headers={"X-RateLimit-Reset": "1767225600"})])
            client = Fetcher(session=session, resolver=_resolver())
            with pytest.raises(FetchError) as exc:
                client.get_json("https://api.github.com/repos/acme/demo/releases")
            assert exc.value.code == "XADM-PKG-440"
            assert str(status) in str(exc.value)
            assert "1767225600" in str(exc.value)

    def test_http_error_maps_to_440_and_requests_exception_to_440(self):
        client = Fetcher(session=FakeSession([FakeResponse(500)]), resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/a")
        assert exc.value.code == "XADM-PKG-440"
        client = Fetcher(session=FakeSession([RuntimeError("boom")]), resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_bytes("https://example.com/a")
        assert exc.value.code == "XADM-PKG-440"

    def test_invalid_json_uses_parse_error_code(self):
        client = Fetcher(session=FakeSession([FakeResponse(200, b"not-json")]), resolver=_resolver())
        with pytest.raises(FetchError) as exc:
            client.get_json("https://example.com/index.json", parse_error_code="XADM-PKG-441")
        assert exc.value.code == "XADM-PKG-441"
        assert fetcher_module.CHUNK_SIZE > 0
