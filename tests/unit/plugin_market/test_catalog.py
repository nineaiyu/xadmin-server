# -*- coding: utf-8 -*-
"""插件市场目录 / 详情 / 更新检测 / 内置包投影 / 源刷新单测（mock 契约与 fetcher）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from plugin_market.models import PluginMarketEntry, PluginMarketReview, PluginMarketSource
from plugin_market.services import catalog as catalog_module
from plugin_market.services import catalog_detail as detail_module
from plugin_market.services import catalog_refresh as refresh_module
from plugin_market.services.catalog import list_catalog, version_compatible
from plugin_market.services.catalog_detail import compute_updates, get_plugin_detail
from plugin_market.services.catalog_refresh import refresh_all_sources, refresh_source
from plugin_market.services.catalog_refresh import test_source as probe_source
from plugin_market.services.errors import PluginMarketError
from plugin_market.services.fetcher import FetchError

from identity.models import UserInfo

pytestmark = pytest.mark.django_db

SHA_A = "a" * 64
SHA_B = "b" * 64


def _version(version: str = "0.1.0", *, host: str = "", sdk: str = "", sha256: str = SHA_A, **extra):
    data = {
        "version": version,
        "host": host,
        "sdk": {"backend": sdk, "frontend": ""},
        "published_at": "2026-12-21T00:00:00Z",
        "size": 100,
        "sha256": sha256,
        "signature": None,
        "download_url": f"https://example.com/plugins/demo-{version}.xadminpkg",
        "permissions": ["extension.register"],
        "changelog": f"changes for {version}",
        "deprecated": False,
    }
    data.update(extra)
    return data


class FakeContract:
    def __init__(self, installations=None, plugins=None, grants=None):
        self.installations = list(installations or [])
        self.plugins = list(plugins or [])
        self.grants = dict(grants or {})

    def list_installed_packages(self):
        return self.installations

    def list_runtime_plugins(self):
        return self.plugins

    def list_package_grants(self, package_id):
        return self.grants.get(package_id, [])


def _source(name: str, *, priority: int = 100, url: str = "https://example.com/index.json", **extra):
    return PluginMarketSource.objects.create(
        name=name,
        source_type=extra.pop("source_type", "index"),
        url=url,
        config=extra.pop("config", {}),
        priority=priority,
        **extra,
    )


def _entry(source, package_id="demo_plugin", *, name="Demo Plugin", versions=None, **extra):
    return PluginMarketEntry.objects.create(
        source=source,
        package_id=package_id,
        name=name,
        summary=extra.pop("summary", f"{name} summary"),
        latest_version=extra.pop("latest_version", "0.1.0"),
        categories=extra.pop("categories", []),
        tags=extra.pop("tags", []),
        author="xadmin",
        license="MIT",
        icon="",
        homepage="",
        repository="",
        versions=versions if versions is not None else [_version()],
        metadata={"description": f"{name} description"},
        **extra,
    )


def _patch_contract(monkeypatch, contract):
    monkeypatch.setattr(catalog_module, "runtime_contract", lambda: contract)
    monkeypatch.setattr(detail_module, "runtime_contract", lambda: contract)


class FakeIndexFetcher:
    def __init__(self, payload=None, *, not_modified=False, error=None):
        self.payload = payload
        self.not_modified = not_modified
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def get_json(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        if self.not_modified:
            return None, SimpleNamespace(etag="", last_modified="")
        return self.payload, SimpleNamespace(etag='"etag-1"', last_modified="Wed, 21 Oct 2026 07:28:00 GMT")


def _index_payload(plugin_id="demo_plugin", version="0.1.0"):
    return {
        "schemaVersion": 1,
        "plugins": [
            {
                "id": plugin_id,
                "name": "Demo Plugin",
                "summary": "demo",
                "latest": version,
                "versions": [
                    {
                        "version": version,
                        "sha256": SHA_A,
                        "downloadUrl": "plugins/demo.xadminpkg",
                        "size": 10,
                    }
                ],
            }
        ],
    }


class TestSourceRefresh:
    def test_refresh_success_replaces_entries_and_updates_cache(self):
        source = _source("索引源A")
        fetcher = FakeIndexFetcher(_index_payload())
        result = refresh_source(source, fetcher=fetcher)

        assert result["ok"] is True
        assert result["entries"] == 1
        assert result["not_modified"] is False
        source.refresh_from_db()
        assert source.etag == '"etag-1"'
        assert source.last_modified == "Wed, 21 Oct 2026 07:28:00 GMT"
        assert source.last_error == ""
        assert source.last_refreshed_at is not None
        entry = PluginMarketEntry.objects.get(source=source)
        assert entry.package_id == "demo_plugin"
        assert entry.versions[0]["download_url"] == "https://example.com/plugins/demo.xadminpkg"
        url, kwargs = fetcher.calls[0]
        assert url == "https://example.com/index.json"
        assert "example.com" in kwargs["allowed_hosts"]
        assert kwargs["parse_error_code"] == "XADM-PKG-441"

    def test_refresh_failure_keeps_old_entries_and_records_last_error(self):
        source = _source("索引源B")
        _entry(source)
        fetcher = FakeIndexFetcher(error=FetchError("XADM-PKG-440", "插件源不可达"))
        result = refresh_source(source, fetcher=fetcher)

        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-440"
        source.refresh_from_db()
        assert "不可达" in source.last_error
        assert PluginMarketEntry.objects.filter(source=source).count() == 1

    def test_refresh_invalid_index_keeps_snapshot(self):
        source = _source("索引源C")
        _entry(source)
        result = refresh_source(source, fetcher=FakeIndexFetcher({"schemaVersion": 2, "plugins": []}))
        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-441"
        assert PluginMarketEntry.objects.filter(source=source).count() == 1

    def test_official_empty_url_records_error_without_raising(self):
        source = _source("官方空地址源", is_system=True, url="")
        result = refresh_source(source, fetcher=FakeIndexFetcher({}))
        assert result["ok"] is False
        assert result["problems"][0]["code"] == "XADM-PKG-440"
        source.refresh_from_db()
        assert "未配置索引地址" in source.last_error

    def test_not_modified_keeps_entries_and_updates_time(self):
        source = _source("索引源D")
        _entry(source)
        result = refresh_source(source, fetcher=FakeIndexFetcher(not_modified=True))
        assert result["ok"] is True
        assert result["not_modified"] is True
        assert result["entries"] == 1
        source.refresh_from_db()
        assert source.last_refreshed_at is not None
        assert source.last_error == ""

    def test_test_source_does_not_persist(self):
        source = _source("索引源E")
        payload = _index_payload("probe_plugin")
        result = probe_source(source, fetcher=FakeIndexFetcher(payload))
        assert result["ok"] is True
        assert result["entries"] == 1
        assert PluginMarketEntry.objects.filter(source=source).count() == 0
        failed = probe_source(source, fetcher=FakeIndexFetcher(error=FetchError("XADM-PKG-444", "被拒")))
        assert failed["ok"] is False
        assert failed["problems"][0]["code"] == "XADM-PKG-444"

    def test_refresh_all_sources_isolates_failures(self, monkeypatch):
        _source("批量源1", priority=1)
        _source("批量源2", priority=2)
        calls: list[int] = []

        def _fake_refresh(source, *, fetcher=None):
            calls.append(source.pk)
            if source.name == "批量源2":
                raise RuntimeError("boom")
            return {"ok": True}

        monkeypatch.setattr(refresh_module, "refresh_source", _fake_refresh)
        stats = refresh_all_sources()
        assert stats["total"] >= 3
        assert stats["refreshed"] >= 1
        assert stats["failed"] >= 1
        assert stats["ok"] is False
        assert any("boom" in item["error"] for item in stats["errors"])
        assert len(calls) == stats["total"]


class TestCatalogQuery:
    @pytest.fixture
    def dataset(self, monkeypatch, normal_user):
        primary_source = _source("主源", priority=5)
        secondary_source = _source("副源", priority=10)
        _entry(
            primary_source,
            "alpha_plugin",
            name="Alpha Plugin",
            summary="alpha summary",
            categories=["runtime"],
            tags=["tag1"],
            latest_version="2.0.0",
            versions=[_version("1.0.0"), _version("2.0.0", sha256=SHA_B)],
        )
        _entry(
            secondary_source,
            "alpha_plugin",
            name="Alpha Plugin Alt",
            summary="alpha alt",
            categories=["runtime"],
            tags=["tag1"],
            latest_version="1.5.0",
            versions=[_version("1.5.0")],
        )
        _entry(
            secondary_source,
            "beta_plugin",
            name="Beta Plugin",
            summary="beta summary",
            categories=["data"],
            tags=["beta"],
            latest_version="0.5.0",
            versions=[_version("0.5.0", host=">=99.0,<100")],
        )
        contract = FakeContract(
            installations=[
                {"package_id": "alpha_plugin", "version": "1.0.0", "mode": "runtime", "enabled": True},
            ],
            plugins=[{"id": "alpha_plugin", "version": "1.0.0", "enabled": True}],
            grants={"alpha_plugin": [{"package_id": "alpha_plugin", "permission": "extension.register"}]},
        )
        _patch_contract(monkeypatch, contract)
        other_user = UserInfo.objects.create_user(username="lisi", password="Test@123456")
        PluginMarketReview.objects.create(package_id="alpha_plugin", user=normal_user, rating=5, content="great")
        PluginMarketReview.objects.create(
            package_id="alpha_plugin", user=other_user, rating=1, content="hidden", status="hidden"
        )
        return SimpleNamespace(primary=primary_source, secondary=secondary_source, contract=contract)

    def test_catalog_aggregates_multisource_and_state(self, dataset):
        result = list_catalog(origin="runtime")
        assert result["refreshing"] is False
        assert result["page"] == 1
        assert result["page_size"] == 20
        assert result["total"] == 2
        items = {item["id"]: item for item in result["items"]}
        alpha = items["alpha_plugin"]
        assert alpha["source_id"] == dataset.primary.pk
        assert alpha["source_name"] == "主源"
        assert alpha["other_source_count"] == 1
        assert alpha["installed_version"] == "1.0.0"
        assert alpha["enabled"] is True
        assert alpha["updatable"] is True
        assert alpha["rating_avg"] == 5.0
        assert alpha["rating_count"] == 1
        beta = items["beta_plugin"]
        assert beta["installed_version"] == ""
        assert beta["enabled"] is False
        assert beta["updatable"] is False
        assert beta["rating_count"] == 0
        assert {source["id"] for source in result["sources"]} >= {dataset.primary.pk, dataset.secondary.pk}

    def test_search_tags_category_and_source_filters(self, dataset):
        assert [item["id"] for item in list_catalog(origin="runtime", q="beta")["items"]] == ["beta_plugin"]
        assert [item["id"] for item in list_catalog(origin="runtime", q="tag1")["items"]] == ["alpha_plugin"]
        assert [item["id"] for item in list_catalog(origin="runtime", q="alpha summary")["items"]] == ["alpha_plugin"]
        assert [item["id"] for item in list_catalog(origin="runtime", category="data")["items"]] == ["beta_plugin"]
        by_secondary = list_catalog(origin="runtime", source_id=str(dataset.secondary.pk))
        assert {item["id"] for item in by_secondary["items"]} == {"alpha_plugin", "beta_plugin"}
        assert by_secondary["total"] == 2
        by_primary = list_catalog(origin="runtime", source_id=dataset.primary.pk)
        assert [item["id"] for item in by_primary["items"]] == ["alpha_plugin"]
        assert by_primary["items"][0]["source_id"] == dataset.primary.pk
        assert list_catalog(origin="runtime", source_id="not-int")["items"] == []

    def test_installed_updatable_and_sort_pagination(self, dataset):
        installed = list_catalog(origin="runtime", installed=True)
        assert [item["id"] for item in installed["items"]] == ["alpha_plugin"]
        not_installed = list_catalog(origin="runtime", installed=False)
        assert [item["id"] for item in not_installed["items"]] == ["beta_plugin"]
        updatable = list_catalog(origin="runtime", updatable=True)
        assert [item["id"] for item in updatable["items"]] == ["alpha_plugin"]

        by_name = list_catalog(origin="runtime", sort="name")
        assert [item["name"] for item in by_name["items"]] == ["Alpha Plugin", "Beta Plugin"]
        by_rating = list_catalog(origin="runtime", sort="rating")
        assert by_rating["items"][0]["id"] == "alpha_plugin"
        by_updated = list_catalog(origin="runtime", sort="updated")
        assert by_updated["total"] == 2

        paged = list_catalog(origin="runtime", page=2, page_size=1)
        assert paged["page"] == 2
        assert paged["page_size"] == 1
        assert paged["total"] == 2
        assert len(paged["items"]) == 1
        clamped = list_catalog(origin="runtime", page=0, page_size=1000)
        assert clamped["page"] == 1
        assert clamped["page_size"] == 100

        with pytest.raises(PluginMarketError) as exc:
            list_catalog(origin="invalid")
        assert exc.value.code == "XADM-PKG-441"

    def test_builtin_projection_and_mixed_origin(self, dataset):
        builtin = list_catalog(origin="builtin", page_size=100)
        assert builtin["total"] > 0
        assert builtin["total"] == len(builtin["items"])
        ids = {item["id"] for item in builtin["items"]}
        assert "devtools" in ids
        devtools = next(item for item in builtin["items"] if item["id"] == "devtools")
        assert devtools["origin"] == "builtin"
        assert devtools["source_type"] == "builtin"
        assert devtools["source_id"] == ""
        assert devtools["installed_version"] == devtools["latest_version"]
        assert devtools["updatable"] is False
        assert devtools["modules"]
        assert all({"id", "name", "level", "enabled"} <= set(module) for module in devtools["modules"])
        assert list_catalog(origin="builtin", source_id=dataset.primary.pk)["items"] == []

        mixed = list_catalog(origin="all")
        mixed_ids = {item["id"] for item in mixed["items"]}
        assert {"alpha_plugin", "beta_plugin", "devtools"} <= mixed_ids
        assert mixed["total"] >= builtin["total"]

    def test_detail_runtime_and_compatibility(self, dataset):
        detail = get_plugin_detail("alpha_plugin")
        assert detail["origin"] == "runtime"
        assert detail["source_id"] == dataset.primary.pk
        assert len(detail["sources"]) == 2
        assert len(detail["other_sources"]) == 1
        assert detail["installed_version"] == "1.0.0"
        assert detail["enabled"] is True
        assert detail["updatable"] is True
        assert detail["granted_permissions"] == ["extension.register"]
        assert detail["rating"]["average"] == 5.0
        assert detail["rating"]["count"] == 1
        assert detail["rating"]["summary"]["5"] == 1
        assert len(detail["reviews"]) == 1
        assert detail["reviews"][0]["rating"] == 5
        assert [item["version"] for item in detail["versions"]] == ["2.0.0", "1.0.0"]
        assert all(item["compatible"] is True for item in detail["versions"])
        assert all(item["installable"] is True for item in detail["versions"])

        beta = get_plugin_detail("beta_plugin")
        assert beta["versions"][0]["compatible"] is False
        assert beta["updatable"] is False

        detail_by_source = get_plugin_detail("alpha_plugin", source_id=dataset.secondary.pk)
        assert detail_by_source["source_id"] == dataset.secondary.pk
        assert detail_by_source["latest_version"] == "1.5.0"

        with pytest.raises(PluginMarketError) as exc:
            get_plugin_detail("missing_plugin")
        assert exc.value.code == "XADM-PKG-442"

    def test_detail_builtin(self, dataset, normal_user):
        PluginMarketReview.objects.create(package_id="devtools", user=normal_user, rating=4, content="useful")
        detail = get_plugin_detail("devtools")
        assert detail["origin"] == "builtin"
        assert detail["source_type"] == "builtin"
        assert detail["source_id"] == ""
        assert detail["installed_version"] == detail["latest_version"]
        assert detail["updatable"] is False
        assert detail["modules"]
        assert detail["versions"][0]["version"] == detail["latest_version"]
        assert detail["versions"][0]["compatible"] is True
        assert detail["rating"]["count"] == 1

    def test_updates_only_returns_higher_compatible_version(self, dataset, monkeypatch):
        updates = compute_updates()
        assert updates["problems"] == []
        assert updates["total"] == 1
        item = updates["items"][0]
        assert item["package_id"] == "alpha_plugin"
        assert item["installed_version"] == "1.0.0"
        assert item["latest_version"] == "2.0.0"
        assert item["source_id"] == dataset.primary.pk
        assert item["changelog"] == "changes for 2.0.0"

        contract = FakeContract(
            installations=[{"package_id": "beta_plugin", "version": "0.4.0", "mode": "runtime", "enabled": True}],
            plugins=[{"id": "beta_plugin", "version": "0.4.0", "enabled": True}],
        )
        _patch_contract(monkeypatch, contract)
        assert compute_updates()["items"] == []

        PluginMarketEntry.objects.all().delete()
        empty = compute_updates()
        assert empty["items"] == []
        assert empty["problems"][0]["code"] == "XADM-PKG-442"

    def test_version_compatibility_specifiers(self):
        assert version_compatible({"host": "", "sdk": {"backend": ""}}) is True
        assert version_compatible({"host": ">=6.0,<7", "sdk": {"backend": ">=2,<3"}}) is True
        assert version_compatible({"host": ">=99.0", "sdk": {"backend": ""}}) is False
        assert version_compatible({"host": "", "sdk": {"backend": ">=99"}}) is False
        assert version_compatible({"host": "not-a-spec", "sdk": {"backend": ""}}) is False
