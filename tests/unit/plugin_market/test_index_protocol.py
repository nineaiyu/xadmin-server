# -*- coding: utf-8 -*-
"""插件市场索引协议解析与上限校验单测（不依赖数据库与外网）。"""

from __future__ import annotations

import pytest
from plugin_market.services.index_protocol import (
    MAX_DESCRIPTION_BYTES,
    MAX_PLUGINS,
    MAX_VERSIONS,
    IndexValidationError,
    parse_index,
)

INDEX_URL = "https://example.com/plugins/index.json"
SHA256 = "a" * 64


def _version(version: str = "0.1.0", **overrides):
    data = {
        "version": version,
        "host": ">=6.0,<7",
        "sdk": {"backend": ">=2,<3"},
        "publishedAt": "2026-12-21T00:00:00Z",
        "size": 12345,
        "sha256": SHA256,
        "downloadUrl": f"demo-{version}.xadminpkg",
        "permissions": ["extension.register"],
        "changelog": "新增示例",
        "deprecated": False,
    }
    data.update(overrides)
    return data


def _plugin(**overrides):
    data = {
        "id": "demo_plugin",
        "name": "Demo Plugin",
        "summary": "示例插件",
        "description": "纯文本摘要",
        "categories": ["runtime"],
        "tags": ["example"],
        "author": "xadmin",
        "license": "MIT",
        "homepage": "https://example.com/demo",
        "repository": "https://github.com/xadmin/demo",
        "icon": "icons/demo.png",
        "latest": "0.1.0",
        "versions": [_version()],
    }
    data.update(overrides)
    return data


def _index(plugins=None, **overrides):
    data = {
        "schemaVersion": 1,
        "source": {"id": "official", "name": "xadmin 官方插件源"},
        "generatedAt": "2026-12-21T00:00:00Z",
        "plugins": [_plugin()] if plugins is None else plugins,
    }
    data.update(overrides)
    return data


class TestIndexProtocolValid:
    def test_minimal_index_normalizes_and_resolves_relative_url(self):
        parsed = parse_index(_index(), index_url=INDEX_URL)

        assert parsed["schemaVersion"] == 1
        assert parsed["source"] == {"id": "official", "name": "xadmin 官方插件源"}
        assert len(parsed["plugins"]) == 1
        plugin = parsed["plugins"][0]
        assert plugin["id"] == "demo_plugin"
        assert plugin["latest"] == "0.1.0"
        version = plugin["versions"][0]
        assert version["download_url"] == "https://example.com/plugins/demo-0.1.0.xadminpkg"
        assert version["sha256"] == SHA256
        assert version["size"] == 12345
        assert version["sdk"] == {"backend": ">=2,<3", "frontend": ""}
        assert version["permissions"] == ["extension.register"]

    def test_absolute_download_url_and_sha_uppercase_normalized(self):
        version = _version(sha256="A" * 64, downloadUrl="https://cdn.example.com/demo.xadminpkg")
        parsed = parse_index(_index([_plugin(versions=[version])]), index_url=INDEX_URL)
        stored = parsed["plugins"][0]["versions"][0]
        assert stored["download_url"] == "https://cdn.example.com/demo.xadminpkg"
        assert stored["sha256"] == "a" * 64

    def test_latest_defaults_to_first_version_and_optional_fields_default(self):
        plugin = _plugin(latest="", icon="", homepage="", repository="", categories=[], tags=[])
        del plugin["latest"]
        parsed = parse_index(_index([plugin]), index_url=INDEX_URL)
        assert parsed["plugins"][0]["latest"] == "0.1.0"

    def test_empty_plugins_list_allowed(self):
        parsed = parse_index(_index([]), index_url=INDEX_URL)
        assert parsed["plugins"] == []


class TestIndexProtocolInvalid:
    @pytest.mark.parametrize("schema_version", [None, 0, 2, "1", True])
    def test_schema_version_must_be_integer_one(self, schema_version):
        payload = _index()
        if schema_version is None:
            payload.pop("schemaVersion")
        else:
            payload["schemaVersion"] = schema_version
        with pytest.raises(IndexValidationError) as exc:
            parse_index(payload, index_url=INDEX_URL)
        assert exc.value.code == "XADM-PKG-441"

    def test_top_level_must_be_object(self):
        with pytest.raises(IndexValidationError):
            parse_index([], index_url=INDEX_URL)

    def test_plugins_count_over_limit_rejected(self):
        plugins = [_plugin(id=f"p{index}") for index in range(MAX_PLUGINS + 1)]
        with pytest.raises(IndexValidationError) as exc:
            parse_index(_index(plugins), index_url=INDEX_URL)
        assert "上限" in str(exc.value)

    def test_versions_count_over_limit_rejected(self):
        versions = [_version(f"0.1.{index}") for index in range(MAX_VERSIONS + 1)]
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(versions=versions)]), index_url=INDEX_URL)

    def test_description_bytes_over_limit_rejected(self):
        plugin = _plugin(description="中" * ((MAX_DESCRIPTION_BYTES // 3) + 1))
        with pytest.raises(IndexValidationError) as exc:
            parse_index(_index([plugin]), index_url=INDEX_URL)
        assert "字节" in str(exc.value)

    def test_name_too_long_or_empty_rejected(self):
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(name="x" * 201)]), index_url=INDEX_URL)
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(name="   ")]), index_url=INDEX_URL)

    def test_invalid_sha256_rejected(self):
        for bad in ["", "abc", "z" * 64, "a" * 63]:
            with pytest.raises(IndexValidationError) as exc:
                parse_index(_index([_plugin(versions=[_version(sha256=bad)])]), index_url=INDEX_URL)
            assert exc.value.code == "XADM-PKG-441"

    def test_invalid_version_rejected(self):
        for bad in ["", "not-a-version", "1.0 beta!"]:
            with pytest.raises(IndexValidationError):
                parse_index(_index([_plugin(versions=[_version(version=bad)])]), index_url=INDEX_URL)

    def test_duplicate_plugin_id_rejected(self):
        with pytest.raises(IndexValidationError) as exc:
            parse_index(_index([_plugin(), _plugin()]), index_url=INDEX_URL)
        assert "重复" in str(exc.value)

    def test_latest_not_in_versions_rejected(self):
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(latest="9.9.9")]), index_url=INDEX_URL)

    @pytest.mark.parametrize(
        "bad_url",
        ["ftp://example.com/demo.xadminpkg", "https://user:pass@example.com/demo.xadminpkg", "javascript:alert(1)"],
    )
    def test_bad_absolute_download_url_rejected(self, bad_url):
        with pytest.raises(IndexValidationError) as exc:
            parse_index(_index([_plugin(versions=[_version(downloadUrl=bad_url)])]), index_url=INDEX_URL)
        assert exc.value.code == "XADM-PKG-441"

    def test_relative_download_url_without_index_url_rejected(self):
        with pytest.raises(IndexValidationError):
            parse_index(_index(), index_url="")

    def test_bad_homepage_or_permissions_rejected(self):
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(homepage="example.com/demo")]), index_url=INDEX_URL)
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(versions=[_version(permissions=["*"])])]), index_url=INDEX_URL)
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(versions=[_version(permissions=["invalid"])])]), index_url=INDEX_URL)

    def test_invalid_id_and_missing_versions_rejected(self):
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(id="BadId")]), index_url=INDEX_URL)
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(versions=[])]), index_url=INDEX_URL)
        with pytest.raises(IndexValidationError):
            parse_index(_index([_plugin(versions=[_version(size=-1)])]), index_url=INDEX_URL)
