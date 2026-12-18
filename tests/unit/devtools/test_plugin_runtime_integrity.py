# -*- coding: utf-8 -*-
"""运行时插件本地落位目录完整性复核单测：校验和复核 / 策略开关 / 同步拒绝与告警."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from common.core.plugin.lifecycle import PluginState
from devtools.services.plugin_control_plane import get_installation, upsert_installation
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity import (
    INSTALLED_CHECKSUMS_FILENAME,
    LOCAL_VERIFY_ENV,
    local_verify_mode,
    verify_installation_integrity,
)
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)


@pytest.fixture(autouse=True)
def _clean_verify_env(monkeypatch):
    monkeypatch.delenv(LOCAL_VERIFY_ENV, raising=False)


def _archive(tmp_path: Path, package_id: str = "acme_int", version: str = "0.1.0") -> Path:
    staging = tmp_path / f"staging-{package_id}-{version}"
    plugin_dir = write_plugin(staging, package_id, version=version, source=plugin_source("v1", search=True))
    return build_plugin_archive(plugin_dir, tmp_path / "archives" / f"{package_id}-{version}.xadminpkg")


def _tamper(root: Path, package_id: str = "acme_int") -> None:
    (root / package_id / "plugin.py").write_text(plugin_source("evil", search=True), encoding="utf-8")


class TestIntegrityVerification:
    @pytest.mark.django_db
    def test_installed_archive_verifies_ok_and_preserves_checksums(self, tmp_path):
        archive = _archive(tmp_path)
        root = tmp_path / "runtime"
        host = RuntimePluginHost(root)
        assert host.install_archive(archive, enable=True)["ok"] is True
        assert (root / "acme_int" / INSTALLED_CHECKSUMS_FILENAME).is_file()

        result = host.verify_installation("acme_int")

        assert result["ok"] is True
        assert result["integrity"] == "ok"
        assert result["problems"] == []
        assert host.status("acme_int")["integrity"] == "ok"
        entry = next(item for item in host.health()["plugins"] if item["id"] == "acme_int")
        assert entry["integrity"] == "ok"

    @pytest.mark.django_db
    def test_tampered_file_detected_and_sync_rejects_in_strict_mode(self, tmp_path):
        archive = _archive(tmp_path)
        root = tmp_path / "runtime"
        host = RuntimePluginHost(root)
        assert host.install_archive(archive, enable=True)["ok"] is True
        _tamper(root)

        verified = host.verify_installation("acme_int")

        assert verified["ok"] is False
        assert verified["integrity"] == "mismatch"
        assert verified["problems"][0]["code"] == "XADM-PKG-402"

        summary = host.sync()
        assert summary["ok"] is False
        assert any(item["code"] == "XADM-PKG-402" for item in summary["problems"])
        plugin = next(item for item in summary["plugins"] if item["id"] == "acme_int")
        assert plugin["enabled"] is False
        assert "XADM-PKG-402" in plugin["error"]
        assert host.manager.get("acme_int").state is not PluginState.ENABLED

    @pytest.mark.django_db
    def test_warn_mode_records_problem_but_keeps_plugin_loaded(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "warn")
        archive = _archive(tmp_path)
        root = tmp_path / "runtime"
        host = RuntimePluginHost(root)
        assert host.install_archive(archive, enable=True)["ok"] is True
        _tamper(root)

        with caplog.at_level(logging.WARNING):
            summary = host.sync()

        assert summary["ok"] is False
        assert any(item["code"] == "XADM-PKG-402" for item in summary["problems"])
        plugin = next(item for item in summary["plugins"] if item["id"] == "acme_int")
        assert plugin["enabled"] is True
        assert host.manager.get("acme_int").state is PluginState.ENABLED
        assert any("完整性" in record.getMessage() for record in caplog.records)

    @pytest.mark.django_db
    def test_off_mode_skips_verification(self, tmp_path, monkeypatch):
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "off")
        archive = _archive(tmp_path)
        root = tmp_path / "runtime"
        host = RuntimePluginHost(root)
        assert host.install_archive(archive, enable=True)["ok"] is True
        _tamper(root)

        verified = host.verify_installation("acme_int")
        summary = host.sync()

        assert verified["ok"] is True and verified["integrity"] == "skipped"
        assert summary["ok"] is True
        assert host.manager.get("acme_int").state is PluginState.ENABLED

    def test_invalid_mode_warns_and_falls_back_to_strict(self, monkeypatch, caplog):
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "bogus")

        with caplog.at_level(logging.WARNING):
            assert local_verify_mode() == "strict"

        assert any("XADMIN_PLUGIN_LOCAL_VERIFY" in record.getMessage() for record in caplog.records)

    @pytest.mark.django_db
    def test_non_archive_installation_is_skipped(self, tmp_path):
        write_plugin(tmp_path / "runtime", "acme_dir", source=plugin_source("v1"))
        upsert_installation("acme_dir", version="1.0.0", source="directory", artifact_sha256="a" * 64)

        report = verify_installation_integrity("acme_dir", tmp_path / "runtime", get_installation("acme_dir"))

        assert report.status == "skipped" and report.ok
        assert verify_installation_integrity("ghost", tmp_path / "runtime", None).status == "skipped"

    @pytest.mark.django_db
    def test_missing_checksums_and_manifest_version_mismatch_are_mismatches(self, tmp_path):
        archive = _archive(tmp_path)
        root = tmp_path / "runtime"
        host = RuntimePluginHost(root)
        assert host.install_archive(archive)["ok"] is True

        manifest_path = root / "acme_int" / "xadmin.json"
        manifest_path.write_text(
            manifest_path.read_text(encoding="utf-8").replace('"0.1.0"', '"9.9.9"'),
            encoding="utf-8",
        )
        tampered = host.verify_installation("acme_int")
        assert tampered["integrity"] == "mismatch"
        assert tampered["problems"][0]["code"] == "XADM-PKG-402"

        (root / "acme_int" / INSTALLED_CHECKSUMS_FILENAME).unlink()
        missing = host.verify_installation("acme_int")
        assert missing["integrity"] == "mismatch"
        assert "XADM-PKG-402" in {item["code"] for item in missing["problems"]}

    def test_verify_unknown_plugin_returns_301(self, tmp_path):
        host = RuntimePluginHost(tmp_path)

        result = host.verify_installation("ghost")

        assert result["ok"] is False
        assert result["integrity"] == "skipped"
        assert result["problems"][0]["code"] == "XADM-PKG-301"
