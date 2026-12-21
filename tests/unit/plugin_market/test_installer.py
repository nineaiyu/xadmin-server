# -*- coding: utf-8 -*-
"""插件市场在线安装 / 升级单测：sha256 校验、归档清单校验、契约调用与审计。"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from plugin_market.models import PluginMarketEntry, PluginMarketSource
from plugin_market.services import installer as installer_module
from plugin_market.services.errors import PluginMarketError
from plugin_market.services.installer import install_from_catalog, upgrade_from_catalog

pytestmark = pytest.mark.django_db


def _archive_bytes(package_id: str = "demo_plugin", version: str = "1.0.0", *, member: str = "manifest.json") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, json.dumps({"schemaVersion": 2, "id": package_id, "version": version}))
    return buffer.getvalue()


def _version(version: str = "1.0.0", *, sha256: str, host: str = "", **extra):
    data = {
        "version": version,
        "host": host,
        "sdk": {"backend": "", "frontend": ""},
        "published_at": "2026-12-21T00:00:00Z",
        "size": len(_archive_bytes()),
        "sha256": sha256,
        "signature": None,
        "download_url": "https://example.com/plugins/demo.xadminpkg",
        "permissions": ["extension.register"],
        "changelog": "notes",
        "deprecated": False,
    }
    data.update(extra)
    return data


class FakeDownloadFetcher:
    def __init__(self, data: bytes, *, sha256: str | None = None, error: Exception | None = None):
        self.data = data
        self.sha256 = sha256
        self.error = error
        self.calls: list[dict] = []

    def download(self, url, target, **kwargs):
        self.calls.append({"url": url, "target": str(target), **kwargs})
        if self.error is not None:
            raise self.error
        Path(target).write_bytes(self.data)
        digest = self.sha256 if self.sha256 is not None else hashlib.sha256(self.data).hexdigest()
        return SimpleNamespace(sha256=digest, size=len(self.data))


class FakeHostContract:
    def __init__(self, payload=None):
        self.payload = payload or {
            "ok": True,
            "package_id": "demo_plugin",
            "version": "1.0.0",
            "problems": [],
            "error": "",
        }
        self.install_calls: list[dict] = []
        self.upgrade_calls: list[dict] = []
        self.audits: list[dict] = []

    def runtime_install_archive(self, archive_path, *, enable=False, overwrite=False, actor=None):
        path = Path(archive_path)
        self.install_calls.append(
            {
                "path": str(path),
                "exists": path.is_file(),
                "data": path.read_bytes() if path.is_file() else b"",
                "enable": enable,
                "overwrite": overwrite,
                "actor": actor,
            }
        )
        return self.payload

    def runtime_upgrade_archive(self, archive_path, *, actor=None):
        path = Path(archive_path)
        self.upgrade_calls.append({"path": str(path), "exists": path.is_file(), "actor": actor})
        return self.payload

    def record_plugin_audit(self, action, package_id, *, state="", error="", detail=None, actor=None):
        self.audits.append(
            {
                "action": action,
                "package_id": package_id,
                "state": state,
                "error": error,
                "detail": dict(detail or {}),
                "actor": actor,
            }
        )


def _setup_source(
    version: str = "1.0.0", *, data: bytes | None = None, package_id: str = "demo_plugin", **version_extra
):
    blob = data if data is not None else _archive_bytes(package_id, version)
    sha256 = hashlib.sha256(blob).hexdigest()
    source = PluginMarketSource.objects.create(
        name=f"市场源-{package_id}-{version}",
        source_type="index",
        url="https://example.com/index.json",
        config={},
    )
    entry = PluginMarketEntry.objects.create(
        source=source,
        package_id=package_id,
        name="Demo Plugin",
        summary="demo",
        latest_version=version,
        categories=[],
        tags=[],
        author="",
        license="",
        icon="",
        homepage="",
        repository="",
        versions=[_version(version, sha256=sha256, **version_extra)],
        metadata={},
    )
    return source, entry, blob, sha256


def _patch_contract(monkeypatch, contract):
    monkeypatch.setattr(installer_module, "runtime_contract", lambda: contract)


ACTOR = SimpleNamespace(username="admin", is_authenticated=True)


class TestInstallFromCatalog:
    def test_install_success_calls_contract_and_audits(self, monkeypatch):
        source, _entry, blob, sha256 = _setup_source()
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        fetcher = FakeDownloadFetcher(blob)

        payload = install_from_catalog(
            source.pk,
            "demo_plugin",
            enable=True,
            force=True,
            actor=ACTOR,
            fetcher=fetcher,
        )

        assert payload["ok"] is True
        assert payload["package_id"] == "demo_plugin"
        assert len(host.install_calls) == 1
        call = host.install_calls[0]
        assert call["exists"] is True
        assert call["data"] == blob
        assert call["enable"] is True
        assert call["overwrite"] is True
        assert call["actor"] is ACTOR
        assert fetcher.calls[0]["url"] == "https://example.com/plugins/demo.xadminpkg"
        assert "example.com" in fetcher.calls[0]["allowed_hosts"]
        assert fetcher.calls[0]["allow_private_network"] is False
        assert len(host.audits) == 1
        audit = host.audits[0]
        assert audit["action"] == "market_install"
        assert audit["package_id"] == "demo_plugin"
        assert audit["state"] == "installed"
        assert audit["actor"] is ACTOR
        assert audit["detail"] == {
            "source_id": source.pk,
            "package_id": "demo_plugin",
            "version": "1.0.0",
            "sha256": sha256,
            "problems": [],
        }

    def test_install_archive_manifest_uses_xadmin_json_fallback(self, monkeypatch):
        data = _archive_bytes("demo_plugin", "1.0.0", member="xadmin.json")
        source, _entry, blob, _sha = _setup_source(data=data)
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        payload = install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert payload["ok"] is True
        assert len(host.install_calls) == 1

    def test_sha256_mismatch_rejected_with_443(self, monkeypatch):
        source, _entry, blob, _sha = _setup_source()
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        fetcher = FakeDownloadFetcher(blob, sha256="f" * 64)

        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=fetcher)

        assert exc.value.code == "XADM-PKG-443"
        assert host.install_calls == []
        assert host.audits == []

    def test_manifest_id_mismatch_rejected_with_443(self, monkeypatch):
        data = _archive_bytes("evil_plugin", "1.0.0")
        source, _entry, blob, _sha = _setup_source(data=data)
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert exc.value.code == "XADM-PKG-443"
        assert "不一致" in str(exc.value)
        assert host.install_calls == []

    def test_manifest_version_mismatch_rejected_with_443(self, monkeypatch):
        data = _archive_bytes("demo_plugin", "9.9.9")
        source, _entry, blob, _sha = _setup_source(data=data)
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert exc.value.code == "XADM-PKG-443"
        assert host.install_calls == []

    def test_corrupt_archive_rejected_with_443(self, monkeypatch):
        bad = b"not-a-zip-archive"
        source, _entry, blob, _sha = _setup_source(data=bad)
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert exc.value.code == "XADM-PKG-443"

    def test_missing_index_sha256_version_not_selectable(self, monkeypatch):
        source, entry, blob, _sha = _setup_source()
        entry.versions = [_version("1.0.0", sha256="")]
        entry.save(update_fields=["versions", "updated_at"])
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert exc.value.code == "XADM-PKG-442"

    def test_missing_entry_version_or_source_rejected_with_442(self, monkeypatch):
        source, _entry, blob, _sha = _setup_source()
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        fetcher = FakeDownloadFetcher(blob)

        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "missing_plugin", fetcher=fetcher)
        assert exc.value.code == "XADM-PKG-442"

        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", version="9.9.9", fetcher=fetcher)
        assert exc.value.code == "XADM-PKG-442"

        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(999999, "demo_plugin", fetcher=fetcher)
        assert exc.value.code == "XADM-PKG-442"

        source.enabled = False
        source.save(update_fields=["enabled", "updated_at"])
        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=fetcher)
        assert exc.value.code == "XADM-PKG-442"

    def test_incompatible_or_missing_digest_version_not_selectable(self, monkeypatch):
        data = _archive_bytes("demo_plugin", "2.0.0")
        source, _entry, blob, _sha = _setup_source("2.0.0", data=data, host=">=99.0,<100")
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        with pytest.raises(PluginMarketError) as exc:
            install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert exc.value.code == "XADM-PKG-442"

    def test_host_failure_payload_passes_through_and_audit_failed(self, monkeypatch):
        source, _entry, blob, _sha = _setup_source()
        failure = {
            "ok": False,
            "package_id": "demo_plugin",
            "version": "1.0.0",
            "error": "签名校验失败",
            "problems": [{"code": "XADM-PKG-401", "message": "签名校验失败"}],
        }
        host = FakeHostContract(payload=failure)
        _patch_contract(monkeypatch, host)

        payload = install_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))

        assert payload == failure
        assert host.audits[0]["state"] == "failed"
        assert host.audits[0]["error"] == "签名校验失败"
        assert host.audits[0]["detail"]["problems"] == failure["problems"]


class TestUpgradeFromCatalog:
    def test_upgrade_success_calls_upgrade_and_audits(self, monkeypatch):
        source, _entry, blob, sha256 = _setup_source()
        host = FakeHostContract(
            payload={"ok": True, "package_id": "demo_plugin", "version": "1.0.0", "problems": [], "error": ""}
        )
        _patch_contract(monkeypatch, host)

        payload = upgrade_from_catalog(source.pk, "demo_plugin", actor=ACTOR, fetcher=FakeDownloadFetcher(blob))

        assert payload["ok"] is True
        assert len(host.upgrade_calls) == 1
        assert host.upgrade_calls[0]["exists"] is True
        assert host.upgrade_calls[0]["actor"] is ACTOR
        assert host.install_calls == []
        audit = host.audits[0]
        assert audit["action"] == "market_upgrade"
        assert audit["state"] == "upgraded"
        assert audit["detail"]["sha256"] == sha256

    def test_upgrade_version_mismatch_rejected_before_contract(self, monkeypatch):
        data = _archive_bytes("demo_plugin", "0.9.0")
        source, _entry, blob, _sha = _setup_source("1.0.0", data=data)
        host = FakeHostContract()
        _patch_contract(monkeypatch, host)
        with pytest.raises(PluginMarketError) as exc:
            upgrade_from_catalog(source.pk, "demo_plugin", fetcher=FakeDownloadFetcher(blob))
        assert exc.value.code == "XADM-PKG-443"
        assert host.upgrade_calls == []
