# -*- coding: utf-8 -*-
"""GitHub Releases 源适配单测（注入假 fetcher，不访问真实网络）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from plugin_market.services.errors import PluginMarketError
from plugin_market.services.github import build_releases_url, fetch_releases

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64


class FakeFetcher:
    def __init__(self, payload, *, sidecar: bytes = b"", error: Exception | None = None):
        self.payload = payload
        self.sidecar = sidecar
        self.error = error
        self.calls: list[tuple[str, dict]] = []
        self.bytes_calls: list[tuple[str, dict]] = []

    def get_json(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.payload, None

    def get_bytes(self, url, **kwargs):
        self.bytes_calls.append((url, kwargs))
        return SimpleNamespace(data=self.sidecar)


def _source(**config):
    base = {"repo": "acme/demo-plugin"}
    base.update(config)
    return SimpleNamespace(source_type="github", config=base, url="", allow_private_network=False)


def _release(tag="v1.2.0", *, assets=None, draft=False, prerelease=False, name="Demo", body="notes"):
    return {
        "tag_name": tag,
        "name": name,
        "body": body,
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-12-21T00:00:00Z",
        "html_url": f"https://github.com/acme/demo-plugin/releases/tag/{tag}",
        "assets": assets if assets is not None else [_asset(f"demo-{tag}.xadminpkg")],
    }


def _asset(
    name, *, digest=None, url="https://github.com/acme/demo-plugin/releases/download/v1.2.0/demo.xadminpkg", size=100
):
    data = {"name": name, "size": size, "browser_download_url": url}
    if digest is not None:
        data["digest"] = digest
    return data


class TestGithubFetch:
    def test_url_and_headers_with_token(self, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_MARKET_GITHUB_TOKEN", "ghp_test")
        fetcher = FakeFetcher([_release(assets=[_asset("demo-1.2.0.xadminpkg", digest=f"sha256:{DIGEST_A}")])])
        fetch_releases(_source(), fetcher=fetcher)
        url, kwargs = fetcher.calls[0]
        assert url == "https://api.github.com/repos/acme/demo-plugin/releases?per_page=20"
        headers = kwargs["headers"]
        assert headers["Accept"] == "application/vnd.github+json"
        assert headers["X-GitHub-Api-Version"] == "2022-11-28"
        assert headers["Authorization"] == "Bearer ghp_test"
        assert kwargs["allowed_hosts"] == {"api.github.com"}

    def test_build_releases_url_clamps_per_page(self):
        assert build_releases_url("a/b", 200).endswith("per_page=50")
        assert build_releases_url("a/b", 0).endswith("per_page=1")

    def test_digest_has_priority_over_pinned(self):
        asset = _asset("demo-1.2.0.xadminpkg", digest=f"sha256:{DIGEST_A}")
        fetcher = FakeFetcher([_release(assets=[asset])])
        result = fetch_releases(_source(pinned_sha256={"1.2.0": DIGEST_B}), fetcher=fetcher)
        plugin = result["plugins"][0]
        assert plugin["id"] == "demo-plugin"
        assert plugin["latest"] == "1.2.0"
        version = plugin["versions"][0]
        assert version["version"] == "1.2.0"
        assert version["sha256"] == DIGEST_A
        assert version["download_url"] == "https://github.com/acme/demo-plugin/releases/download/v1.2.0/demo.xadminpkg"
        assert result["problems"] == []
        assert fetcher.bytes_calls == []

    def test_sidecar_sha256_used_when_digest_missing(self):
        asset = _asset("demo-1.2.0.xadminpkg")
        sidecar = _asset(
            "demo-1.2.0.xadminpkg.sha256",
            url="https://github.com/acme/demo-plugin/releases/download/v1.2.0/demo.sha256",
        )
        fetcher = FakeFetcher(
            [_release(assets=[asset, sidecar])], sidecar=f"{DIGEST_B}  demo-1.2.0.xadminpkg\n".encode()
        )
        result = fetch_releases(_source(), fetcher=fetcher)
        assert result["plugins"][0]["versions"][0]["sha256"] == DIGEST_B
        assert fetcher.bytes_calls[0][0].endswith("demo.sha256")
        assert result["problems"] == []

    def test_pinned_sha256_used_last(self):
        fetcher = FakeFetcher([_release(assets=[_asset("demo-1.2.0.xadminpkg")])])
        result = fetch_releases(_source(pinned_sha256={"1.2.0": DIGEST_C}), fetcher=fetcher)
        assert result["plugins"][0]["versions"][0]["sha256"] == DIGEST_C

    def test_missing_digest_marks_version_not_installable(self):
        fetcher = FakeFetcher([_release(assets=[_asset("demo-1.2.0.xadminpkg")])])
        result = fetch_releases(_source(), fetcher=fetcher)
        version = result["plugins"][0]["versions"][0]
        assert version["sha256"] == ""
        assert result["problems"] and result["problems"][0]["code"] == "XADM-PKG-441"

    def test_draft_skipped_and_prerelease_skipped_by_default(self):
        releases = [
            _release("v1.3.0", draft=True, assets=[_asset("demo-1.3.0.xadminpkg", digest=f"sha256:{DIGEST_A}")]),
            _release("v1.2.0", prerelease=True, assets=[_asset("demo-1.2.0.xadminpkg", digest=f"sha256:{DIGEST_A}")]),
            _release("v1.1.0", assets=[_asset("demo-1.1.0.xadminpkg", digest=f"sha256:{DIGEST_B}")]),
        ]
        result = fetch_releases(_source(), fetcher=FakeFetcher(releases))
        versions = [item["version"] for item in result["plugins"][0]["versions"]]
        assert versions == ["1.1.0"]
        assert result["plugins"][0]["latest"] == "1.1.0"

    def test_prerelease_included_when_configured(self):
        releases = [
            _release("v2.0.0-rc.1", prerelease=True, assets=[_asset("demo.xadminpkg", digest=f"sha256:{DIGEST_A}")])
        ]
        result = fetch_releases(_source(include_prereleases=True), fetcher=FakeFetcher(releases))
        assert result["plugins"][0]["versions"][0]["version"] == "2.0.0-rc.1"

    def test_non_matching_assets_and_invalid_tag_ignored(self):
        releases = [
            _release("v1.0.0", assets=[_asset("demo-1.0.0.txt", digest=f"sha256:{DIGEST_A}")]),
            _release("not-a-version", assets=[_asset("demo.xadminpkg", digest=f"sha256:{DIGEST_A}")]),
        ]
        result = fetch_releases(_source(), fetcher=FakeFetcher(releases))
        assert result["plugins"] == []
        assert any("版本号非法" in item["message"] for item in result["problems"])

    def test_download_host_outside_whitelist_skipped(self):
        asset = _asset("demo.xadminpkg", digest=f"sha256:{DIGEST_A}", url="https://evil.example.com/demo.xadminpkg")
        result = fetch_releases(_source(), fetcher=FakeFetcher([_release(assets=[asset])]))
        assert result["plugins"] == []
        assert result["problems"][0]["code"] == "XADM-PKG-444"

    def test_rate_limit_error_propagates(self):
        error = PluginMarketError("XADM-PKG-440", "插件源限流或拒绝访问（HTTP 429，重置时间戳 1767225600）")
        with pytest.raises(PluginMarketError) as exc:
            fetch_releases(_source(), fetcher=FakeFetcher([], error=error))
        assert exc.value.code == "XADM-PKG-440"
        assert "429" in exc.value.message

    def test_non_list_payload_rejected_and_invalid_repo_rejected(self):
        with pytest.raises(PluginMarketError) as exc:
            fetch_releases(_source(), fetcher=FakeFetcher({"message": "Not Found"}))
        assert exc.value.code == "XADM-PKG-440"
        with pytest.raises(PluginMarketError) as exc:
            fetch_releases(_source(repo="not-a-repo"), fetcher=FakeFetcher([]))
        assert exc.value.code == "XADM-PKG-445"

    def test_package_id_override_and_multiple_versions(self):
        releases = [
            _release("v1.0.0", assets=[_asset("demo-1.0.0.xadminpkg", digest=f"sha256:{DIGEST_A}")]),
            _release("v1.1.0", assets=[_asset("demo-1.1.0.xadminpkg", digest=f"sha256:{DIGEST_B}")]),
        ]
        result = fetch_releases(_source(package_id="acme_demo"), fetcher=FakeFetcher(releases))
        plugin = result["plugins"][0]
        assert plugin["id"] == "acme_demo"
        assert {item["version"] for item in plugin["versions"]} == {"1.0.0", "1.1.0"}
        assert plugin["latest"] == "1.1.0"
