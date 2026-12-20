# -*- coding: utf-8 -*-
"""启动期 v2 包清单自检守护（``common.core.package.startup.validate_installed_packages``）。

覆盖口径：坏清单必须在「启动期告警 + 严格模式拒绝启动」暴露，而不是静默放行；
v1 ``plugin.json`` 不参与发现，但必须给出带迁移命令的可操作告警。
"""

import json
import logging
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured

from common.core.package import MANIFEST_FILENAME, validate_installed_packages

VALID_MANIFEST = {
    "schemaVersion": 2,
    "id": "my_package",
    "name": "My Package",
    "version": "0.1.0",
    "kind": "third-party",
    "host": ">=6.0,<7",
    "sdk": {"backend": ">=1,<2"},
    "backend": {"apps": ["my_package"]},
    "modules": [{"id": "my_package"}],
}


def _write_package(tmp_path, package="my_package", **overrides):
    directory = tmp_path / package
    directory.mkdir(parents=True, exist_ok=True)
    payload = {**VALID_MANIFEST, "id": package, "backend": {"apps": [package]}, **overrides}
    payload = {key: value for key, value in payload.items() if value is not None}
    (directory / MANIFEST_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    return directory


def _patch_app_configs(monkeypatch, *specs):
    from django.apps import apps as django_apps

    monkeypatch.setattr(
        django_apps,
        "get_app_configs",
        lambda: [SimpleNamespace(label=label, name=label, path=str(path)) for label, path in specs],
    )


def _patch_entry_points(monkeypatch, *entries):
    import importlib.metadata

    points = [SimpleNamespace(name=name, load=loader) for name, loader in entries]
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kwargs: points)
    return points


class TestValidateInstalledPackages:
    def test_valid_package_reports_nothing(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="startup_probe_ok")
        _patch_app_configs(monkeypatch, ("startup_probe_ok", directory))
        _patch_entry_points(monkeypatch)

        assert validate_installed_packages() == []

    def test_v1_only_manifest_warns_with_migrate_command(self, tmp_path, monkeypatch, caplog):
        directory = tmp_path / "v1_only"
        directory.mkdir()
        (directory / "plugin.json").write_text(json.dumps({"id": "v1", "name": "V1", "version": "0.1.0"}))
        _patch_app_configs(monkeypatch, ("v1_only", directory))
        _patch_entry_points(monkeypatch)

        with caplog.at_level(logging.WARNING, logger="xadmin.common.core.package.startup"):
            warnings = validate_installed_packages()

        assert len(warnings) == 1
        assert "XADM-PKG-LEGACY-V1" in warnings[0]
        assert "migrate-plugin" in warnings[0]
        assert str(directory / "plugin.json") in warnings[0]
        assert str(directory / MANIFEST_FILENAME) in warnings[0]
        assert "package validate" in warnings[0]
        assert any("XADM-PKG-LEGACY-V1" in record.getMessage() for record in caplog.records)

    def test_v2_manifest_present_suppresses_v1_warning(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="both_manifests")
        (directory / "plugin.json").write_text(json.dumps({"id": "both_manifests", "name": "Both", "version": "0.1.0"}))
        _patch_app_configs(monkeypatch, ("both_manifests", directory))
        _patch_entry_points(monkeypatch)

        assert validate_installed_packages() == []

    def test_host_mismatch_reported_as_warning(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="startup_probe_host", host=">=9,<10")
        _patch_app_configs(monkeypatch, ("startup_probe_host", directory))
        _patch_entry_points(monkeypatch)

        warnings = validate_installed_packages()

        assert any("不包含当前版本" in warning for warning in warnings)

    def test_broken_manifest_reported_as_warning(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="startup_probe_broken")
        (directory / MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")
        _patch_app_configs(monkeypatch, ("startup_probe_broken", directory))
        _patch_entry_points(monkeypatch)

        warnings = validate_installed_packages()

        assert any("startup_probe_broken" in warning for warning in warnings)
        assert any("XADM-PKG-101" in warning for warning in warnings)

    def test_missing_host_version_warns_once(self, tmp_path, monkeypatch, settings):
        directory = _write_package(tmp_path, package="startup_probe_noversion")
        _patch_app_configs(monkeypatch, ("startup_probe_noversion", directory))
        _patch_entry_points(monkeypatch)
        settings.VERSION = ""

        warnings = validate_installed_packages()

        assert any("settings.VERSION" in warning for warning in warnings)

    def test_strict_mode_raises(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="startup_probe_strict", host=">=9,<10")
        _patch_app_configs(monkeypatch, ("startup_probe_strict", directory))
        _patch_entry_points(monkeypatch)
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT", "1")

        with pytest.raises(ImproperlyConfigured, match="严格模式"):
            validate_installed_packages()

    def test_strict_mode_passes_valid_package(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="startup_probe_strict_ok")
        _patch_app_configs(monkeypatch, ("startup_probe_strict_ok", directory))
        _patch_entry_points(monkeypatch)
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT", "1")

        assert validate_installed_packages() == []

    def test_covers_entry_points(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="entry_startup_probe", host=">=9,<10")
        _patch_app_configs(monkeypatch)
        _patch_entry_points(
            monkeypatch,
            ("entry_startup_probe", lambda: directory / MANIFEST_FILENAME),
        )

        warnings = validate_installed_packages()

        assert any("entry_startup_probe" in warning for warning in warnings)
        assert any("不包含当前版本" in warning for warning in warnings)

    def test_entry_point_custom_exception_is_isolated_and_reported(self, monkeypatch):
        def raise_custom_error():
            raise RuntimeError("broken entry provider")

        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch, ("boom_entry", raise_custom_error))

        warnings = validate_installed_packages()

        assert any("boom_entry" in warning and "XADM-PKG-101" in warning for warning in warnings)
        assert any("broken entry provider" in warning for warning in warnings)

    def test_entry_point_custom_exception_fails_fast_in_strict_mode(self, monkeypatch):
        def raise_custom_error():
            raise RuntimeError("broken entry provider")

        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch, ("boom_entry", raise_custom_error))
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT", "1")

        with pytest.raises(ImproperlyConfigured, match="boom_entry"):
            validate_installed_packages()

    def test_dedupes_entry_point_for_installed_app(self, tmp_path, monkeypatch):
        directory = _write_package(tmp_path, package="dup_startup_probe", host=">=9,<10")
        _patch_app_configs(monkeypatch, ("dup_startup_probe", directory))
        _patch_entry_points(monkeypatch, ("dup_startup_probe", lambda: directory / MANIFEST_FILENAME))

        warnings = validate_installed_packages()

        assert sum("dup_startup_probe" in warning for warning in warnings) == 1
