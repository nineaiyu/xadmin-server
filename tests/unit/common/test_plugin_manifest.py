# -*- coding: utf-8 -*-
"""插件清单（plugin.json）守护：加载 / 字段校验 / 发现 / 启动期严格模式。

覆盖口径：清单是第三方插件与宿主之间唯一机器可读的约定，坏数据必须在「启动期
告警 + doctor 诊断 + 严格模式拒绝启动」三处之一暴露，而不是静默放行。
"""

import json
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured

from common.core.plugin_manifest import (
    MANIFEST_FILENAME,
    PluginManifest,
    PluginManifestError,
    discover_manifests,
    iter_entry_point_manifests,
    load_manifest,
    plugin_manifest_path,
    validate_installed_plugins,
    validate_manifest,
)

VALID_MANIFEST = {
    "id": "my_plugin",
    "name": "My Plugin",
    "version": "0.1.0",
    "description": "演示插件",
    "host": ">=5.1,<6",
    "apps": ["my_plugin"],
    "frontend": {"extensions": "my-plugin"},
    "contracts": ["get_active_superuser_queryset"],
    "modules": ["my_plugin"],
    "requires": [],
}


def _write_plugin(tmp_path, package="my_plugin", **overrides):
    """在临时目录写一个可导入的插件包（含清单），返回包目录。"""
    directory = tmp_path / package
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "__init__.py").write_text("", encoding="utf-8")
    payload = {**VALID_MANIFEST, "id": package, "apps": [package], **overrides}
    payload = {key: value for key, value in payload.items() if value is not None}
    (directory / MANIFEST_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    return directory


def _manifest(**overrides):
    fields = {
        "id": "my_plugin",
        "name": "My Plugin",
        "version": "0.1.0",
        "host": ">=5.1,<6",
        "apps": ("my_plugin",),
        "frontend": {},
        "contracts": (),
    }
    fields.update(overrides)
    return PluginManifest(**fields)


def _patch_app_configs(monkeypatch, *specs):
    from django.apps import apps as django_apps

    monkeypatch.setattr(
        django_apps,
        "get_app_configs",
        lambda: [SimpleNamespace(label=label, name=label, path=str(path)) for label, path in specs],
    )


def _patch_entry_points(monkeypatch, *entries):
    """构造简单 EntryPoint 替身并替换 ``importlib.metadata.entry_points``。"""
    import importlib.metadata

    points = [SimpleNamespace(name=name, load=loader) for name, loader in entries]
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kwargs: points)
    return points


class TestLoadManifest:
    def test_loads_package_directory(self, tmp_path):
        directory = _write_plugin(tmp_path)

        manifest = load_manifest(directory)

        assert manifest.id == "my_plugin"
        assert manifest.name == "My Plugin"
        assert manifest.version == "0.1.0"
        assert manifest.host == ">=5.1,<6"
        assert manifest.apps == ("my_plugin",)
        assert manifest.frontend == {"extensions": "my-plugin"}
        assert manifest.contracts == ("get_active_superuser_queryset",)
        assert manifest.modules == ("my_plugin",)
        assert manifest.requires == ()
        assert manifest.root == directory

    def test_accepts_manifest_file_path(self, tmp_path):
        directory = _write_plugin(tmp_path)
        assert load_manifest(directory / MANIFEST_FILENAME).root == directory

    def test_missing_manifest_raises(self, tmp_path):
        (tmp_path / "empty_plugin").mkdir()
        with pytest.raises(PluginManifestError, match=MANIFEST_FILENAME):
            load_manifest(tmp_path / "empty_plugin")

    def test_loads_distribution_root_with_nested_manifest(self, tmp_path):
        """分发根（pyproject.toml）下唯一一层 ``*/plugin.json`` 可直接定位。"""

        root = tmp_path / "dist_root"
        directory = _write_plugin(root)
        (root / "pyproject.toml").write_text("[project]\nname='my-plugin'\n", encoding="utf-8")

        manifest = load_manifest(root)

        assert manifest.id == "my_plugin"
        assert manifest.root == directory

    def test_ambiguous_nested_manifests_raise(self, tmp_path):
        root = tmp_path / "dist_root"
        _write_plugin(root, package="plugin_a")
        _write_plugin(root, package="plugin_b")

        with pytest.raises(PluginManifestError, match="多个"):
            load_manifest(root)

    def test_broken_json_raises(self, tmp_path):
        directory = _write_plugin(tmp_path)
        (directory / MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")
        with pytest.raises(PluginManifestError, match="不是合法 JSON"):
            load_manifest(directory)

    def test_missing_required_field_raises(self, tmp_path):
        directory = _write_plugin(tmp_path, id=None)
        with pytest.raises(PluginManifestError, match="id"):
            load_manifest(directory)

    def test_wrong_type_for_apps_raises(self, tmp_path):
        directory = _write_plugin(tmp_path, apps="my_plugin")
        with pytest.raises(PluginManifestError, match="apps"):
            load_manifest(directory)

    def test_apps_defaults_to_id(self, tmp_path):
        directory = _write_plugin(tmp_path, apps=None)
        assert load_manifest(directory).apps == ("my_plugin",)


class TestValidateManifest:
    def test_valid_manifest_has_no_problem(self):
        assert validate_manifest(_manifest(), "5.1.1") == []

    def test_bad_id_reported(self):
        problems = validate_manifest(_manifest(id="My-Plugin"), "5.1.1")
        assert any("id" in problem and "不合法" in problem for problem in problems)

    def test_bad_app_label_reported(self):
        problems = validate_manifest(_manifest(apps=("my_plugin", "Bad-App")), "5.1.1")
        assert any("Bad-App" in problem for problem in problems)

    def test_empty_apps_reported(self):
        problems = validate_manifest(_manifest(apps=()), "5.1.1")
        assert any("apps 不能为空" in problem for problem in problems)

    def test_bad_version_reported(self):
        problems = validate_manifest(_manifest(version="not-a-version"), "5.1.1")
        assert any("PEP 440" in problem for problem in problems)

    def test_bad_host_specifier_reported(self):
        problems = validate_manifest(_manifest(host=">=5.1,<"), "5.1.1")
        assert any("不是合法的版本约束" in problem for problem in problems)

    def test_host_mismatch_reported(self):
        problems = validate_manifest(_manifest(host=">=6,<7"), "5.1.1")
        assert any("不包含当前宿主版本 5.1.1" in problem for problem in problems)

    def test_host_check_skipped_without_host_version(self):
        assert validate_manifest(_manifest(host=">=6,<7"), "") == []

    def test_undeclared_contract_reported(self):
        problems = validate_manifest(_manifest(contracts=("NoSuchContract",)), "5.1.1")
        assert any("NoSuchContract" in problem and "未在 common.contracts 声明" in problem for problem in problems)

    def test_frontend_path_traversal_reported(self):
        problems = validate_manifest(_manifest(frontend={"extensions": "../outside"}), "5.1.1")
        assert any("不允许包含 '..'" in problem for problem in problems)

    def test_frontend_absolute_path_reported(self):
        problems = validate_manifest(_manifest(frontend={"extensions": "/etc/passwd"}), "5.1.1")
        assert any("必须是相对路径" in problem for problem in problems)

    def test_frontend_relative_path_accepted(self):
        assert validate_manifest(_manifest(frontend={"extensions": "demo-plugin/v2"}), "5.1.1") == []


class TestPluginManifestPath:
    def test_finds_manifest_of_importable_package(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="manifest_probe_plugin")
        monkeypatch.syspath_prepend(str(tmp_path))

        assert plugin_manifest_path("manifest_probe_plugin") == directory / MANIFEST_FILENAME

    def test_returns_none_for_unknown_package(self):
        assert plugin_manifest_path("no_such_plugin_package_xyz") is None

    def test_returns_none_without_manifest_file(self, tmp_path, monkeypatch):
        directory = tmp_path / "manifest_probe_plain"
        directory.mkdir()
        (directory / "__init__.py").write_text("", encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))

        assert plugin_manifest_path("manifest_probe_plain") is None

    def test_prefers_installed_app_config(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="installed_probe_plugin")
        from django.apps import apps as django_apps

        monkeypatch.setattr(
            django_apps, "get_app_config", lambda label: SimpleNamespace(label=label, path=str(directory))
        )

        assert plugin_manifest_path("installed_probe_plugin") == directory / MANIFEST_FILENAME


class TestDiscoverManifests:
    def test_only_apps_with_manifest_are_discovered(self, tmp_path, monkeypatch):
        with_manifest = _write_plugin(tmp_path, package="discover_probe_plugin")
        plain = tmp_path / "discover_probe_plain"
        plain.mkdir()
        _patch_app_configs(
            monkeypatch,
            ("discover_probe_plugin", with_manifest),
            ("discover_probe_plain", plain),
        )

        manifests = discover_manifests()

        assert [manifest.id for manifest in manifests] == ["discover_probe_plugin"]

    def test_broken_manifest_is_not_silently_dropped(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="discover_probe_broken")
        (directory / MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")
        _patch_app_configs(monkeypatch, ("discover_probe_broken", directory))

        with pytest.raises(PluginManifestError):
            discover_manifests()


class TestEntryPointDiscovery:
    def test_iter_entry_point_manifests_loads_provider_path(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="entry_probe_plugin")
        manifest_file = directory / MANIFEST_FILENAME
        _patch_entry_points(monkeypatch, ("entry_probe_plugin", lambda: manifest_file))

        assert list(iter_entry_point_manifests()) == [("entry_probe_plugin", manifest_file)]

    def test_accepts_string_and_direct_path_values(self, tmp_path, monkeypatch):
        first = _write_plugin(tmp_path, package="entry_str_probe")
        second = _write_plugin(tmp_path, package="entry_direct_probe")
        _patch_entry_points(
            monkeypatch,
            ("entry_str_probe", lambda: str(first / MANIFEST_FILENAME)),
            ("entry_direct_probe", lambda: second / MANIFEST_FILENAME),
        )

        found = dict(iter_entry_point_manifests())

        assert found["entry_str_probe"] == first / MANIFEST_FILENAME
        assert found["entry_direct_probe"] == second / MANIFEST_FILENAME

    def test_bad_entry_points_are_skipped(self, tmp_path, monkeypatch):
        valid = _write_plugin(tmp_path, package="entry_valid_probe")
        missing = tmp_path / "missing" / MANIFEST_FILENAME

        def raise_import_error():
            raise ImportError("no such package")

        def raise_attribute_error():
            raise AttributeError("no plugin_manifest")

        _patch_entry_points(
            monkeypatch,
            ("entry_import_probe", raise_import_error),
            ("entry_attr_probe", raise_attribute_error),
            ("entry_missing_probe", lambda: missing),
            ("entry_valid_probe", lambda: valid / MANIFEST_FILENAME),
        )

        assert list(iter_entry_point_manifests()) == [("entry_valid_probe", valid / MANIFEST_FILENAME)]

    def test_discover_manifests_dedupes_entry_points_against_installed_apps(self, tmp_path, monkeypatch):
        installed = _write_plugin(tmp_path, package="dedupe_probe_installed")
        entry_only = _write_plugin(tmp_path, package="dedupe_probe_entry")
        _patch_app_configs(monkeypatch, ("dedupe_probe_installed", installed))
        _patch_entry_points(
            monkeypatch,
            ("dedupe_probe_installed", lambda: installed / MANIFEST_FILENAME),
            ("dedupe_probe_entry", lambda: entry_only / MANIFEST_FILENAME),
        )

        manifests = discover_manifests()

        assert [manifest.id for manifest in manifests] == ["dedupe_probe_installed", "dedupe_probe_entry"]

    def test_discover_manifests_skips_broken_entry_point(self, tmp_path, monkeypatch):
        valid = _write_plugin(tmp_path, package="entry_discover_valid")
        plain = tmp_path / "entry_discover_plain"
        plain.mkdir()
        _patch_app_configs(monkeypatch, ("entry_discover_plain", plain))

        def boom():
            raise ImportError("broken entry point")

        _patch_entry_points(
            monkeypatch,
            ("entry_discover_broken", boom),
            ("entry_discover_valid", lambda: valid / MANIFEST_FILENAME),
        )

        manifests = discover_manifests()

        assert [manifest.id for manifest in manifests] == ["entry_discover_valid"]

    def test_plugin_manifest_path_falls_back_to_entry_point(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="entry_fallback_probe")
        manifest_file = directory / MANIFEST_FILENAME
        _patch_entry_points(monkeypatch, ("entry_fallback_probe", lambda: manifest_file))

        assert plugin_manifest_path("entry_fallback_probe") == manifest_file

    def test_plugin_manifest_path_entry_point_name_must_match(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="entry_mismatch_probe")
        _patch_entry_points(monkeypatch, ("some_other_name", lambda: directory / MANIFEST_FILENAME))

        assert plugin_manifest_path("entry_mismatch_probe") is None

    def test_validate_installed_plugins_covers_entry_points(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="entry_startup_probe", host=">=9,<10")
        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch, ("entry_startup_probe", lambda: directory / MANIFEST_FILENAME))

        warnings = validate_installed_plugins()

        assert any("不包含当前宿主版本" in warning for warning in warnings)


class TestValidateInstalledPlugins:
    def test_valid_plugin_reports_nothing(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="startup_probe_ok")
        _patch_app_configs(monkeypatch, ("startup_probe_ok", directory))

        assert validate_installed_plugins() == []

    def test_host_mismatch_reported_as_warning(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="startup_probe_host", host=">=9,<10")
        _patch_app_configs(monkeypatch, ("startup_probe_host", directory))

        warnings = validate_installed_plugins()

        assert any("不包含当前宿主版本" in warning for warning in warnings)

    def test_broken_manifest_reported_as_warning(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="startup_probe_broken")
        (directory / MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")
        _patch_app_configs(monkeypatch, ("startup_probe_broken", directory))

        warnings = validate_installed_plugins()

        assert any("startup_probe_broken" in warning for warning in warnings)

    def test_missing_host_version_warns_once(self, tmp_path, monkeypatch, settings):
        directory = _write_plugin(tmp_path, package="startup_probe_noversion")
        _patch_app_configs(monkeypatch, ("startup_probe_noversion", directory))
        settings.VERSION = ""

        warnings = validate_installed_plugins()

        assert any("settings.VERSION" in warning for warning in warnings)

    def test_strict_mode_raises(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="startup_probe_strict", host=">=9,<10")
        _patch_app_configs(monkeypatch, ("startup_probe_strict", directory))
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT", "1")

        with pytest.raises(ImproperlyConfigured, match="严格模式"):
            validate_installed_plugins()

    def test_strict_mode_passes_valid_plugin(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, package="startup_probe_strict_ok")
        _patch_app_configs(monkeypatch, ("startup_probe_strict_ok", directory))
        monkeypatch.setenv("XADMIN_PLUGIN_STRICT", "1")

        assert validate_installed_plugins() == []
