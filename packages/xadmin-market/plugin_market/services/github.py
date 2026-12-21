#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""GitHub Releases 源适配：把 Release 资产归一化为市场目录插件条目.

- 调用 ``GET https://api.github.com/repos/{owner}/{repo}/releases?per_page=<max_releases>``，
  带 ``Accept`` / ``X-GitHub-Api-Version`` 头与可选 ``Authorization: Bearer``；
- 只取文件名匹配 ``asset_pattern`` 且以 ``.xadminpkg`` 结尾的资产；``draft`` 跳过，
  ``prerelease`` 默认跳过（``config.include_prereleases=True`` 才纳入）；
- 摘要优先级：asset ``digest``（``sha256:<hex>``）→ 同名 ``.sha256`` 旁路资产 →
  ``config.pinned_sha256[version]``；三者皆无则标记不可安装并记 problem；
- 403/429 限流由 fetcher 转 ``XADM-PKG-440``（含重置时间提示）；
- 支持注入 ``fetcher``（含假 ``get_json`` / ``get_bytes`` 的桩）便于单测，不访问真实网络。
"""

from __future__ import annotations

import fnmatch
import re
from typing import Any
from urllib.parse import urlsplit

from packaging.version import InvalidVersion, Version

from .errors import CODE_INDEX_INVALID, CODE_SOURCE_CONFIG, CODE_SOURCE_UNREACHABLE, PluginMarketError
from .fetcher import (
    DEFAULT_USER_AGENT,
    Fetcher,
    allowed_hosts_for_source,
    host_allowed,
)
from .sources import REPO_PATTERN, resolve_token

GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_HOST = "api.github.com"
GITHUB_API_VERSION = "2022-11-28"
DEFAULT_MAX_RELEASES = 20
MAX_PER_PAGE = 50
SIDECAR_MAX_BYTES = 1024
SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
SHA256_SEARCH = re.compile(r"([0-9a-fA-F]{64})")

__all__ = ["build_releases_url", "fetch_releases"]


def build_releases_url(repo: str, max_releases: int = DEFAULT_MAX_RELEASES) -> str:
    """构造 Releases API URL（``per_page`` 取 1~50）。"""

    raw = DEFAULT_MAX_RELEASES if max_releases is None else int(max_releases)
    per_page = min(max(raw, 1), MAX_PER_PAGE)
    return f"{GITHUB_API_BASE}/repos/{repo}/releases?per_page={per_page}"


def _request_headers(source: Any) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": DEFAULT_USER_AGENT,
    }
    token = resolve_token(source)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _normalize_version(tag_name: Any) -> str:
    text = str(tag_name or "").strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    try:
        Version(text)
    except InvalidVersion:
        return ""
    return text


def _digest_from_asset(asset: dict[str, Any]) -> str:
    digest = str(asset.get("digest") or "").strip()
    if not digest:
        return ""
    lowered = digest.lower()
    if lowered.startswith("sha256:"):
        candidate = lowered.split(":", 1)[1].strip()
        if SHA256_PATTERN.match(candidate):
            return candidate
    return ""


def _sidecar_sha256(fetcher: Any, sidecar_asset: dict[str, Any], allowed_hosts: set[str]) -> str:
    url = str(sidecar_asset.get("browser_download_url") or "").strip()
    host = urlsplit(url).hostname or ""
    if not url or not host_allowed(host, allowed_hosts):
        return ""
    try:
        result = fetcher.get_bytes(
            url,
            allow_private_network=False,
            allowed_hosts=allowed_hosts,
            max_bytes=SIDECAR_MAX_BYTES,
        )
    except PluginMarketError:
        return ""
    text = result.data.decode("utf-8", errors="ignore").strip()
    token = text.split()[0].strip() if text else ""
    if SHA256_PATTERN.match(token):
        return token.lower()
    match = SHA256_SEARCH.search(text)
    return match.group(1).lower() if match else ""


def _ensure_installable_problem(tag: str, asset_name: str, problems: list[dict[str, Any]]) -> None:
    problems.append(
        {
            "code": CODE_INDEX_INVALID,
            "message": f"Release {tag} 资产 {asset_name} 缺少 sha256 摘要，已标记为不可安装",
        }
    )


def _derived_package_id(repo: str, config: dict[str, Any]) -> str:
    explicit = str(config.get("package_id") or "").strip()
    if explicit:
        return explicit
    name = repo.split("/", 1)[1] if "/" in repo else repo
    normalized = re.sub(r"[^a-z0-9_-]+", "_", name.strip().lower()).strip("_")
    if not normalized or not normalized[0].isalpha():
        normalized = f"gh_{normalized or 'plugin'}"
    return normalized[:128]


def _version_payload(
    version: str,
    release: dict[str, Any],
    asset: dict[str, Any],
    sha256: str,
    download_url: str,
) -> dict[str, Any]:
    raw_size = asset.get("size")
    size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0 else 0
    body = str(release.get("body") or "")
    return {
        "version": version,
        "host": "",
        "sdk": {"backend": "", "frontend": ""},
        "published_at": str(release.get("published_at") or release.get("created_at") or "")[:64],
        "size": size,
        "sha256": sha256,
        "signature": None,
        "download_url": download_url,
        "permissions": [],
        "changelog": body[:8192],
        "deprecated": False,
    }


def _release_asset(release: dict[str, Any], asset_pattern: str) -> dict[str, Any] | None:
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    pattern = asset_pattern.lower()
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if not name.lower().endswith(".xadminpkg"):
            continue
        if not fnmatch.fnmatch(name.lower(), pattern):
            continue
        return asset
    return None


def _matching_sidecar(release: dict[str, Any], asset_name: str) -> dict[str, Any] | None:
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    target = f"{asset_name}.sha256"
    for asset in assets:
        if isinstance(asset, dict) and str(asset.get("name") or "") == target:
            return asset
    return None


def _select_sha256(
    fetcher: Any,
    release: dict[str, Any],
    asset: dict[str, Any],
    version: str,
    pinned: dict[str, Any],
    allowed_hosts: set[str],
) -> str:
    digest = _digest_from_asset(asset)
    if digest:
        return digest
    sidecar = _matching_sidecar(release, str(asset.get("name") or ""))
    if sidecar is not None:
        digest = _sidecar_sha256(fetcher, sidecar, allowed_hosts)
        if digest:
            return digest
    pinned_value = str(pinned.get(version) or "").strip().lower()
    return pinned_value if SHA256_PATTERN.match(pinned_value) else ""


def _plugin_from_release(
    release: dict[str, Any],
    plugin: dict[str, Any] | None,
    *,
    package_id: str,
    repo: str,
    version: str,
    version_entry: dict[str, Any],
) -> dict[str, Any]:
    if plugin is None:
        body = str(release.get("body") or "")
        plugin = {
            "id": package_id,
            "name": str(release.get("name") or package_id)[:200],
            "summary": body[:2000],
            "description": body[:8192],
            "categories": ["github"],
            "tags": ["github"],
            "author": repo.split("/", 1)[0][:128],
            "license": "",
            "icon": "",
            "homepage": str(release.get("html_url") or "")[:512],
            "repository": f"https://github.com/{repo}",
            "latest": version,
            "versions": [],
        }
    versions = plugin["versions"]
    if all(str(item.get("version")) != version for item in versions):
        versions.append(version_entry)
    try:
        if Version(version) > Version(str(plugin["latest"])):
            plugin["latest"] = version
    except InvalidVersion:
        pass
    return plugin


def fetch_releases(source: Any, *, fetcher: Any = None) -> dict[str, Any]:
    """拉取并归一化 GitHub Releases 源，返回 ``{plugins, problems, source}``（不落库）。"""

    raw_config = getattr(source, "config", None)
    config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
    repo = str(config.get("repo") or "").strip()
    if not REPO_PATTERN.match(repo):
        raise PluginMarketError(CODE_SOURCE_CONFIG, "GitHub 源缺少合法 repo（形如 owner/name）")
    include_prereleases = bool(config.get("include_prereleases"))
    asset_pattern = str(config.get("asset_pattern") or "*.xadminpkg")
    max_releases = config.get("max_releases") or DEFAULT_MAX_RELEASES
    raw_pinned = config.get("pinned_sha256")
    pinned: dict[str, Any] = raw_pinned if isinstance(raw_pinned, dict) else {}
    client: Any = fetcher or Fetcher()
    url = build_releases_url(repo, int(max_releases) if str(max_releases).isdigit() else DEFAULT_MAX_RELEASES)
    payload, _result = client.get_json(
        url,
        allow_private_network=False,
        allowed_hosts={GITHUB_API_HOST},
        headers=_request_headers(source),
    )
    if not isinstance(payload, list):
        raise PluginMarketError(CODE_SOURCE_UNREACHABLE, "GitHub Releases 响应不是数组")
    allowed_hosts = allowed_hosts_for_source(source)
    package_id = _derived_package_id(repo, config)
    plugins: dict[str, dict[str, Any]] = {}
    problems: list[dict[str, Any]] = []
    for release in payload:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        if release.get("prerelease") and not include_prereleases:
            continue
        version = _normalize_version(release.get("tag_name"))
        if not version:
            problems.append(
                {
                    "code": CODE_INDEX_INVALID,
                    "message": f"Release {release.get('tag_name')!r} 版本号非法，已跳过",
                }
            )
            continue
        asset = _release_asset(release, asset_pattern)
        if asset is None:
            continue
        download_url = str(asset.get("browser_download_url") or "").strip()
        host = urlsplit(download_url).hostname or ""
        if not download_url or not host_allowed(host, allowed_hosts):
            problems.append(
                {
                    "code": "XADM-PKG-444",
                    "message": f"Release {release.get('tag_name')} 资产下载主机不在白名单：{host or '-'}",
                }
            )
            continue
        sha256 = _select_sha256(client, release, asset, version, pinned, allowed_hosts)
        if not sha256:
            _ensure_installable_problem(str(release.get("tag_name") or ""), str(asset.get("name") or ""), problems)
        entry = _version_payload(version, release, asset, sha256, download_url)
        plugins[package_id] = _plugin_from_release(
            release,
            plugins.get(package_id),
            package_id=package_id,
            repo=repo,
            version=version,
            version_entry=entry,
        )
    return {
        "plugins": list(plugins.values()),
        "problems": problems,
        "source": {"id": repo, "name": repo},
    }
