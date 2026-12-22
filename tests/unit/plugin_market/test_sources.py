# -*- coding: utf-8 -*-
"""插件源配置校验 / 官方源保护 / Token 引用与掩码单测。"""

from __future__ import annotations

import json

import pytest
from django.test import override_settings
from plugin_market.models import PluginMarketSource
from plugin_market.services.errors import PluginMarketError
from plugin_market.services.source_serialize import serialize_source
from plugin_market.services.sources import (
    DEFAULT_OFFICIAL_INDEX_URL,
    OFFICIAL_INDEX_URL_ENV,
    OFFICIAL_SOURCE_NAME,
    SOURCE_TYPE_GITHUB,
    SOURCE_TYPE_INDEX,
    create_source,
    delete_source,
    ensure_official_source,
    get_source,
    list_sources,
    normalize_config,
    official_index_url,
    resolve_token,
    token_configured,
    update_source,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def official(monkeypatch):
    monkeypatch.setenv("XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL", "https://official.example.com/index.json")
    return ensure_official_source()


class TestOfficialSource:
    def test_ensure_official_source_creates_system_index_source(self, official):
        assert official.name == OFFICIAL_SOURCE_NAME
        assert official.is_system is True
        assert official.source_type == SOURCE_TYPE_INDEX
        assert official.priority == 0
        assert official.url == "https://official.example.com/index.json"
        again = ensure_official_source()
        assert again.pk == official.pk
        assert PluginMarketSource.objects.filter(name=OFFICIAL_SOURCE_NAME).count() == 1

    def test_official_url_follows_env(self, official, monkeypatch):
        official.last_error = "old error"
        official.etag = '"old-etag"'
        official.last_modified = "old-modified"
        official.save(update_fields=["last_error", "etag", "last_modified"])
        monkeypatch.setenv("XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL", "https://new.example.com/index.json")
        assert official_index_url() == "https://new.example.com/index.json"
        updated = ensure_official_source()
        updated.refresh_from_db()
        assert updated.url == "https://new.example.com/index.json"
        assert updated.last_error == ""
        assert updated.etag == ""
        assert updated.last_modified == ""

    def test_official_index_url_defaults_to_docs_site_index(self, monkeypatch):
        monkeypatch.delenv(OFFICIAL_INDEX_URL_ENV, raising=False)
        with override_settings(XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL=""):
            assert official_index_url() == DEFAULT_OFFICIAL_INDEX_URL
            source = ensure_official_source()
            assert source.is_system is True
            assert source.source_type == SOURCE_TYPE_INDEX
            assert source.url == DEFAULT_OFFICIAL_INDEX_URL
            assert source.url == "https://docs.dvcloud.xin/plugins/xadmin-plugin-index.json"

    def test_official_index_url_priority_env_settings_default(self, monkeypatch):
        monkeypatch.delenv(OFFICIAL_INDEX_URL_ENV, raising=False)
        with override_settings(XADMIN_PLUGIN_MARKET_OFFICIAL_INDEX_URL="https://settings.example.com/i.json"):
            assert official_index_url() == "https://settings.example.com/i.json"
            monkeypatch.setenv(OFFICIAL_INDEX_URL_ENV, "https://env.example.com/i.json")
            assert official_index_url() == "https://env.example.com/i.json"

    def test_official_source_cannot_be_deleted(self, official):
        with pytest.raises(PluginMarketError) as exc:
            delete_source(official)
        assert exc.value.code == "XADM-PKG-445"
        assert PluginMarketSource.objects.filter(pk=official.pk).exists()

    def test_official_source_cannot_change_url_or_type(self, official):
        for patch in (
            {"url": "https://evil.example.com/index.json"},
            {"source_type": SOURCE_TYPE_GITHUB},
            {"name": "改名"},
            {"config": {"allowed_hosts": ["evil.example.com"]}},
        ):
            with pytest.raises(PluginMarketError) as exc:
                update_source(official, patch)
            assert exc.value.code == "XADM-PKG-445"
        official.refresh_from_db()
        assert official.url == "https://official.example.com/index.json"

    def test_official_source_can_toggle_enabled(self, official):
        paused = update_source(official, {"enabled": False})
        assert paused.enabled is False
        resumed = update_source(official, {"enabled": True})
        assert resumed.enabled is True


class TestSourceCrudValidation:
    def test_create_index_source_and_list_contains_official(self, official):
        source = create_source(
            {
                "name": "企业内网源",
                "source_type": "index",
                "url": "https://intranet.example.com/index.json",
                "allow_private_network": True,
                "config": {"allowed_hosts": ["cdn.intranet.example.com"], "token_setting_key": "MY_INDEX_TOKEN"},
                "priority": 50,
            }
        )
        assert source.is_system is False
        assert source.config["allowed_hosts"] == ["cdn.intranet.example.com"]
        names = [item.name for item in list_sources()]
        assert names[0] == OFFICIAL_SOURCE_NAME
        assert "企业内网源" in names

    @pytest.mark.parametrize(
        "payload",
        [
            {"name": "", "source_type": "index", "url": "https://a.example.com/i.json"},
            {"name": "x", "source_type": "git", "url": "https://a.example.com/i.json"},
            {"name": "x", "source_type": "index", "url": ""},
            {"name": "x", "source_type": "index", "url": "ftp://a.example.com/i.json"},
            {"name": "x", "source_type": "index", "url": "https://user:pass@a.example.com/i.json"},
            {"name": "x", "source_type": "index", "url": "https://a.example.com/i.json", "config": {"unknown": 1}},
            {
                "name": "x",
                "source_type": "index",
                "url": "https://a.example.com/i.json",
                "config": {"token": "plaintext-secret"},
            },
            {"name": "x", "source_type": "github", "url": "https://a.example.com/i.json", "config": {"repo": "a/b"}},
            {"name": "x", "source_type": "github", "config": {"repo": "invalid"}},
            {"name": "x", "source_type": "github", "config": {"repo": "a/b", "max_releases": 51}},
            {"name": "x", "source_type": "github", "config": {"repo": "a/b", "token_setting_key": "bad key"}},
        ],
    )
    def test_invalid_source_payload_rejected(self, payload):
        with pytest.raises(PluginMarketError) as exc:
            create_source(payload)
        assert exc.value.code == "XADM-PKG-445"

    def test_duplicate_source_name_rejected(self, official):
        create_source({"name": "重复源", "source_type": "index", "url": "https://a.example.com/i.json"})
        with pytest.raises(PluginMarketError) as exc:
            create_source({"name": "重复源", "source_type": "index", "url": "https://b.example.com/i.json"})
        assert exc.value.code == "XADM-PKG-445"

    def test_create_github_source_normalizes_defaults(self):
        source = create_source({"name": " gh源 ", "source_type": "github", "config": {"repo": "acme/plugins"}})
        assert source.name == "gh源"
        assert source.url == ""
        assert source.config == {
            "repo": "acme/plugins",
            "asset_pattern": "*.xadminpkg",
            "include_prereleases": False,
            "max_releases": 20,
            "pinned_sha256": {},
        }

    def test_update_custom_source_fields_and_duplicate_name(self, official):
        first = create_source({"name": "源一", "source_type": "index", "url": "https://a.example.com/i.json"})
        create_source({"name": "源二", "source_type": "index", "url": "https://b.example.com/i.json"})
        updated = update_source(first, {"name": "源一改", "enabled": False, "priority": 5})
        assert updated.name == "源一改"
        assert updated.enabled is False
        assert updated.priority == 5
        with pytest.raises(PluginMarketError) as exc:
            update_source(updated, {"name": "源二"})
        assert exc.value.code == "XADM-PKG-445"

    def test_get_source_missing_raises_not_found(self):
        with pytest.raises(PluginMarketError) as exc:
            get_source(999999)
        assert exc.value.code == "XADM-PKG-442"

    def test_delete_custom_source_cascades(self, official):
        source = create_source({"name": "待删源", "source_type": "index", "url": "https://a.example.com/i.json"})
        delete_source(source.pk)
        assert not PluginMarketSource.objects.filter(pk=source.pk).exists()


class TestTokenMasking:
    def test_token_reference_resolved_from_env_and_never_serialized(self, official, monkeypatch):
        monkeypatch.setenv("MY_SOURCE_TOKEN", "super-secret-token-value")
        source = create_source(
            {
                "name": "带令牌源",
                "source_type": "index",
                "url": "https://a.example.com/i.json",
                "config": {"token_setting_key": "MY_SOURCE_TOKEN"},
            }
        )
        assert resolve_token(source) == "super-secret-token-value"
        assert token_configured(source) is True
        payload = serialize_source(source)
        assert payload["token_configured"] is True
        assert payload["token_masked"] == "******"
        serialized = json.dumps(payload, ensure_ascii=False)
        assert "super-secret-token-value" not in serialized
        assert payload["config"]["token_setting_key"] == "MY_SOURCE_TOKEN"

    def test_github_token_env_fallback(self, official, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_MARKET_GITHUB_TOKEN", raising=False)
        source = create_source({"name": "gh源", "source_type": "github", "config": {"repo": "acme/plugins"}})
        assert token_configured(source) is False
        monkeypatch.setenv("XADMIN_PLUGIN_MARKET_GITHUB_TOKEN", "ghp_secret")
        assert resolve_token(source) == "ghp_secret"
        payload = serialize_source(source)
        assert payload["token_configured"] is True
        assert "ghp_secret" not in json.dumps(payload, ensure_ascii=False)

    def test_normalize_config_rejects_plaintext_token_fields(self):
        with pytest.raises(PluginMarketError) as exc:
            normalize_config(SOURCE_TYPE_INDEX, {"authorization": "Bearer x"})
        assert exc.value.code == "XADM-PKG-445"
