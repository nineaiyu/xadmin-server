# -*- coding: utf-8 -*-
"""运行时插件本地落位目录完整性复核单测：校验和复核 / 策略开关 / 同步拒绝与告警."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from common.core.plugin.lifecycle import PluginState
from devtools.models import PackageInstallation
from devtools.services.plugin_control_plane import get_installation, upsert_installation
from devtools.services.plugin_runtime_host import RuntimePluginHost
from devtools.services.plugin_runtime_integrity import (
    INSTALLED_CHECKSUMS_FILENAME,
    LOCAL_VERIFY_ENV,
    InstallationIntegrity,
    RuntimeIntegrityMixin,
    integrity_status_map,
    local_verify_mode,
    verify_installation_integrity,
    verify_installations,
)
from devtools.services.plugin_runtime_integrity_cache import invalidate_integrity_cache
from tests.unit.devtools._plugin_runtime_helpers import (  # noqa: F401 自动清理插件进程级单例
    build_plugin_archive,
    clean_runtime_globals,
    plugin_source,
    write_plugin,
)


@pytest.fixture(autouse=True)
def _clean_verify_env(monkeypatch):
    monkeypatch.delenv(LOCAL_VERIFY_ENV, raising=False)
    invalidate_integrity_cache()
    yield
    invalidate_integrity_cache()


class _BrokenInstallationManager:
    def filter(self, *args, **kwargs):
        raise RuntimeError("control plane database unavailable")


class _FakeIntegrityHost(RuntimeIntegrityMixin):
    def __init__(self, root: Path, *, order: tuple[str, ...] = (), state_backend: str = "db") -> None:
        self._root = root
        self._lock = threading.RLock()
        self._order = order
        self._manifests: dict[str, object] = {}
        self._manager = SimpleNamespace(get=lambda _package_id: None)
        self._sync_problems = []
        self.state_backend = state_backend
        self.deactivated: list[str] = []

    def _discover_locked(self):
        return []

    def _deactivate_locked(self, package_id: str) -> None:
        self.deactivated.append(package_id)

    def _record_watch_failure(self, message: str) -> None:
        return None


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
        assert any(item["source"] == "integrity" and item["code"] == "XADM-PKG-402" for item in plugin["error_details"])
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


class TestIntegrityUnavailable:
    def test_db_read_failure_returns_unavailable_blocking_and_deactivates(self, tmp_path, monkeypatch):
        host = _FakeIntegrityHost(tmp_path, order=("acme_int",))
        monkeypatch.setattr(PackageInstallation, "objects", _BrokenInstallationManager())

        reports = host._integrity_reports_locked()

        report = reports["acme_int"]
        assert report.status == "unavailable"
        assert report.blocking is True
        assert report.ok is False
        assert report.problems[0].code == "XADM-PKG-402"
        assert "控制面" in report.problems[0].message
        assert host._apply_integrity_locked("acme_int", report) is False
        assert host.deactivated == ["acme_int"]
        assert host._sync_problems

    def test_warn_mode_allows_unavailable_with_warning(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "warn")
        host = _FakeIntegrityHost(tmp_path, order=("acme_int",))
        monkeypatch.setattr(PackageInstallation, "objects", _BrokenInstallationManager())

        with caplog.at_level(logging.WARNING):
            report = host._integrity_reports_locked()["acme_int"]
            allowed = host._apply_integrity_locked("acme_int", report)

        assert report.status == "unavailable" and report.blocking is True
        assert allowed is True
        assert host.deactivated == []
        assert any("控制面安装记录不可用" in record.getMessage() for record in caplog.records)

    def test_off_mode_skips_unavailable_check(self, tmp_path, monkeypatch):
        monkeypatch.setenv(LOCAL_VERIFY_ENV, "off")
        host = _FakeIntegrityHost(tmp_path, order=("acme_int",))
        (tmp_path / "acme_int").mkdir()
        monkeypatch.setattr(PackageInstallation, "objects", _BrokenInstallationManager())

        assert host._integrity_reports_locked() == {}
        result = host.verify_installation("acme_int")
        assert result["ok"] is True and result["integrity"] == "skipped"

    def test_promote_path_is_not_silently_skipped_on_db_failure(self, tmp_path, monkeypatch):
        host = _FakeIntegrityHost(tmp_path, order=("acme_int",))
        monkeypatch.setattr(PackageInstallation, "objects", _BrokenInstallationManager())

        report = host._promote_if_needed_locked("acme_int", InstallationIntegrity("acme_int", "ok"))
        assert report.status == "unavailable" and report.blocking is True and report.ok is False

        allowed = host._apply_integrity_locked("acme_int", InstallationIntegrity("acme_int", "ok"), enabled=True)
        assert allowed is False
        assert host.deactivated == ["acme_int"]

    def test_verify_installations_and_status_map_expose_unavailable(self, tmp_path, monkeypatch):
        monkeypatch.setattr(PackageInstallation, "objects", _BrokenInstallationManager())
        root = tmp_path / "runtime"

        strict = verify_installations(["acme_int"], root)
        assert strict["acme_int"].status == "unavailable"
        assert strict["acme_int"].blocking is True and strict["acme_int"].ok is False
        assert integrity_status_map(["acme_int"], root) == {"acme_int": "unavailable"}

        relaxed = verify_installations(["acme_int"], root, fail_closed=False)
        assert relaxed["acme_int"].status == "skipped" and relaxed["acme_int"].ok is True
        assert integrity_status_map(["acme_int"], root, fail_closed=False) == {"acme_int": "skipped"}


@pytest.mark.django_db
def test_bytecode_cache_is_ignored_by_integrity_scan(tmp_path):
    archive = _archive(tmp_path)
    root = tmp_path / "runtime"
    host = RuntimePluginHost(root)
    assert host.install_archive(archive, enable=True)["ok"] is True

    cache_dir = root / "acme_int" / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "plugin.cpython-314.pyc").write_bytes(b"bytecode")
    (root / "acme_int" / "helper.pyc").write_bytes(b"bytecode")

    assert host.verify_installation("acme_int")["ok"] is True

    (root / "acme_int" / "extra.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert host.verify_installation("acme_int")["ok"] is False
