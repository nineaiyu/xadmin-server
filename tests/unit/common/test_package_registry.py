# -*- coding: utf-8 -*-
"""统一包注册表守护：发现去重 / 注册态 / 依赖与契约校验 / 问题码。"""

import importlib.metadata
import json
import logging
from types import SimpleNamespace

import pytest

import common.contracts as core_contracts
from common.core.package import (
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    PackageManifest,
    PackageRecord,
    discover_package_records,
    package_dict,
    validate_package_registry,
)

BASE_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-app",
    "name": "Acme App",
    "version": "0.1.0",
    "backend": {"apps": ["acme_app"]},
}


def _manifest(package_id, **overrides):
    fields = {
        "id": package_id,
        "name": package_id,
        "version": "0.1.0",
    }
    fields.update(overrides)
    return PackageManifest(**fields)


def _record(manifest, source="xadmin.json", entry="", manifest_path="", registered=True):
    return PackageRecord(
        manifest=manifest,
        source=source,
        entry=entry or manifest.id,
        manifest_path=manifest_path,
        registered=registered,
    )


def _codes(problems):
    return [problem.code for problem in problems]


def _app_config(label, path, name=None, verbose_name=None):
    return SimpleNamespace(
        label=label,
        name=name or label,
        path=str(path),
        verbose_name=verbose_name if verbose_name is not None else label,
    )


def _write_manifest(directory, payload):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "xadmin.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _patch_app_configs(monkeypatch, *configs):
    from django.apps import apps as django_apps

    monkeypatch.setattr(django_apps, "get_app_configs", lambda: list(configs))


def _patch_entry_points(monkeypatch, package_points=()):
    package_eps = [SimpleNamespace(name=name, load=loader) for name, loader in package_points]

    def fake_entry_points(**kwargs):
        return package_eps if kwargs.get("group") == "xadmin.packages" else []

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)


class TestValidatePackageRegistry:
    def test_valid_registry_has_no_problems(self):
        records = [
            _record(_manifest("base", version="1.0.0")),
            _record(
                _manifest(
                    "app",
                    requires=("base>=1,<2",),
                    modules=(ModuleDeclaration(id="app_core", depends=("base_core",)),),
                    contracts=ContractsDeclaration(
                        provides=(ContractRef("acme.widget", "1"),),
                        requires=(ContractRef("Menu", "1"), ContractRef("acme.widget", "1")),
                    ),
                )
            ),
            _record(_manifest("base-extra", modules=(ModuleDeclaration(id="base_core"),))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert problems == []

    def test_duplicate_package_id_reports_201(self):
        records = [_record(_manifest("dup"), entry="first"), _record(_manifest("dup"), entry="second")]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-201" in _codes(problems)
        assert any(problem.package == "dup" for problem in problems if problem.code == "XADM-PKG-201")

    def test_duplicate_package_id_reports_both_manifest_paths(self):
        first_path = "/tmp/first/xadmin.json"
        second_path = "/tmp/second/xadmin.json"
        records = [
            _record(_manifest("dup"), manifest_path=first_path),
            _record(_manifest("dup"), manifest_path=second_path),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        problem = next(item for item in problems if item.code == "XADM-PKG-201")
        assert first_path in problem.message
        assert second_path in problem.message
        assert problem.path == second_path
        assert problem.related_path == first_path

    def test_duplicate_module_id_reports_202(self):
        records = [
            _record(_manifest("first", modules=(ModuleDeclaration(id="shared"),))),
            _record(_manifest("second", modules=(ModuleDeclaration(id="shared"),))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-202" in _codes(problems)
        assert any(problem.module == "shared" for problem in problems if problem.code == "XADM-PKG-202")

    def test_missing_package_requires_reports_203(self):
        records = [_record(_manifest("app", requires=("missing-pkg>=1,<2",)))]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-203" in _codes(problems)

    def test_package_requires_version_mismatch_reports_203(self):
        records = [
            _record(_manifest("base", version="1.0.0")),
            _record(_manifest("app", requires=("base>=2,<3",))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-203" in _codes(problems)

    def test_package_requires_invalid_specifier_reports_203(self):
        records = [
            _record(_manifest("base", version="1.0.0")),
            _record(_manifest("app", requires=("base>=2 <=",))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-203" in _codes(problems)

    def test_missing_module_depends_reports_204(self):
        records = [_record(_manifest("app", modules=(ModuleDeclaration(id="app_core", depends=("ghost_mod",)),)))]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-204" in _codes(problems)
        assert any(problem.module == "app_core" for problem in problems if problem.code == "XADM-PKG-204")

    def test_contract_requires_core_contract_resolves(self):
        assert "Menu" in core_contracts.__all__
        records = [_record(_manifest("app", contracts=ContractsDeclaration(requires=(ContractRef("Menu", "1"),))))]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-205" not in _codes(problems)

    def test_contract_requires_package_provides_resolves_same_major(self):
        records = [
            _record(
                _manifest("provider", contracts=ContractsDeclaration(provides=(ContractRef("acme.widget", "1.2"),)))
            ),
            _record(_manifest("consumer", contracts=ContractsDeclaration(requires=(ContractRef("acme.widget", "1"),)))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-205" not in _codes(problems)

    def test_contract_requires_mismatch_or_missing_reports_205(self):
        records = [
            _record(_manifest("provider", contracts=ContractsDeclaration(provides=(ContractRef("acme.widget", "1"),)))),
            _record(
                _manifest(
                    "consumer",
                    contracts=ContractsDeclaration(
                        requires=(ContractRef("acme.widget", "2"), ContractRef("acme.missing", "1"))
                    ),
                )
            ),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert _codes(problems).count("XADM-PKG-205") == 2

    def test_module_dependency_cycle_reports_207(self):
        records = [
            _record(_manifest("first", modules=(ModuleDeclaration(id="mod_a", depends=("mod_b",)),))),
            _record(_manifest("second", modules=(ModuleDeclaration(id="mod_b", depends=("mod_a",)),))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        cycle_problems = [problem for problem in problems if problem.code == "XADM-PKG-207"]
        assert cycle_problems
        assert {problem.module for problem in cycle_problems} == {"mod_a", "mod_b"}

    def test_package_requires_cycle_reports_213(self):
        records = [
            _record(_manifest("alpha", requires=("beta",)), manifest_path="/tmp/alpha/xadmin.json"),
            _record(_manifest("beta", requires=("alpha",)), manifest_path="/tmp/beta/xadmin.json"),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        cycle_problems = [problem for problem in problems if problem.code == "XADM-PKG-213"]
        assert len(cycle_problems) == 1
        assert "alpha -> beta -> alpha" in cycle_problems[0].message
        assert cycle_problems[0].package == "alpha"
        assert cycle_problems[0].path == "/tmp/alpha/xadmin.json"

    def test_package_requires_self_cycle_reports_213(self):
        records = [_record(_manifest("self_pkg", requires=("self_pkg",)))]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        cycle_problems = [problem for problem in problems if problem.code == "XADM-PKG-213"]
        assert len(cycle_problems) == 1
        assert "self_pkg -> self_pkg" in cycle_problems[0].message

    def test_linear_package_requires_chain_has_no_cycle(self):
        records = [
            _record(_manifest("base")),
            _record(_manifest("middle", requires=("base>=1",))),
            _record(_manifest("top", requires=("middle>=1",))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-213" not in _codes(problems)

    def test_registry_and_runtime_solver_share_package_cycle_code(self):
        from common.core.plugin.dependencies import resolve_plugin_order

        records = [
            _record(_manifest("alpha", requires=("beta",))),
            _record(_manifest("beta", requires=("alpha",))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")
        resolution = resolve_plugin_order([record.manifest for record in records])

        assert [problem.code for problem in problems if problem.code == "XADM-PKG-213"]
        assert [problem.code for problem in resolution.problems] == ["XADM-PKG-213"]

    def test_self_dependency_reports_207(self):
        records = [_record(_manifest("app", modules=(ModuleDeclaration(id="mod_a", depends=("mod_a",)),)))]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        assert "XADM-PKG-207" in _codes(problems)

    def test_host_and_sdk_incompatibility_reports_206(self, settings):
        settings.VERSION = "5.1.1"
        records = [
            _record(_manifest("hosted", host=">=6,<7")),
            _record(_manifest("sdk-bound", sdk_backend=">=2,<3")),
        ]

        problems = validate_package_registry(records)

        incompatible = [problem for problem in problems if problem.code == "XADM-PKG-206"]
        assert {problem.package for problem in incompatible} == {"hosted", "sdk-bound"}

    def test_registry_falls_back_to_settings_version_and_sdk_constant(self, settings):
        settings.VERSION = "6.0.0"
        records = [
            _record(_manifest("hosted", host=">=6,<7", sdk_backend=">=1,<2")),
        ]

        problems = validate_package_registry(records)

        assert "XADM-PKG-206" not in _codes(problems)

    def test_registry_explicit_versions_override_defaults(self, settings):
        settings.VERSION = "5.1.1"
        records = [
            _record(_manifest("hosted", host=">=6,<7", sdk_backend=">=2,<3")),
        ]

        problems = validate_package_registry(records, host_version="6.0.0", sdk_backend_version="2")

        assert "XADM-PKG-206" not in _codes(problems)


class TestPackageDict:
    def test_matches_cli_dto_shape(self):
        manifest = _manifest(
            "acme-crm",
            name="Acme CRM",
            version="0.1.0",
            kind="third-party",
            description="示例",
            host=">=5.1,<6",
            sdk_backend=">=1,<2",
            sdk_frontend="^1",
            modules=(ModuleDeclaration(id="acme_crm", name="CRM", depends=("core_rbac",), owner="acme_crm"),),
            backend=BackendDeclaration(apps=("acme_crm",)),
            frontend=FrontendDeclaration(
                package="@acme/crm-ui",
                mode="bundled",
                i18n="acmeCrm",
                extensions="acme-crm",
            ),
        )
        record = _record(
            manifest,
            source="xadmin.json",
            entry="acme_crm",
            manifest_path="/tmp/acme_crm/xadmin.json",
            registered=True,
        )

        data = package_dict(record)

        assert data["id"] == "acme-crm"
        assert data["sdk"] == {"backend": ">=1,<2", "frontend": "^1"}
        assert data["apps"] == ["acme_crm"]
        assert data["runtime"] == {"capabilities": [], "requiresRestart": True}
        assert data["modules"] == [
            {
                "id": "acme_crm",
                "name": "CRM",
                "level": "optional",
                "depends": ["core_rbac"],
                "owner": "acme_crm",
                "frontend": {"views": [], "api": [], "i18n": []},
            }
        ]
        assert data["frontend"] == {
            "mode": "bundled",
            "package": "@acme/crm-ui",
            "extensions": "acme-crm",
            "i18n": "acmeCrm",
            "contributions": "",
        }
        assert data["source"] == "xadmin.json"
        assert data["entry"] == "acme_crm"
        assert data["manifest_path"] == "/tmp/acme_crm/xadmin.json"
        assert data["registered"] is True

    def test_includes_publisher_metadata(self):
        manifest = _manifest(
            "acme-crm",
            authors=("Alice", "Bob"),
            license="MIT",
            homepage="https://example.com/acme",
            repository="https://github.com/acme/crm",
            tags=("crm", "sales"),
            icon="assets/icon.png",
        )

        data = package_dict(_record(manifest))

        assert data["authors"] == ["Alice", "Bob"]
        assert data["license"] == "MIT"
        assert data["homepage"] == "https://example.com/acme"
        assert data["repository"] == "https://github.com/acme/crm"
        assert data["tags"] == ["crm", "sales"]
        assert data["icon"] == "assets/icon.png"


class TestDiscoverPackageRecords:
    @pytest.fixture(autouse=True)
    def _isolate_project_dir(self, settings, tmp_path):
        """隔离仓库根官方清单：发现测试只看到用例内构造的临时项目目录。"""

        settings.PROJECT_DIR = str(tmp_path)

    def test_discovers_installed_v2_manifest(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        manifest_path = _write_manifest(tmp_path / "acme_app", BASE_MANIFEST)
        config = _app_config("acme_app", tmp_path / "acme_app")
        _patch_app_configs(monkeypatch, config)
        _patch_entry_points(monkeypatch)

        records = discover_package_records()

        assert len(records) == 1
        record = records[0]
        assert record.source == "xadmin.json"
        assert record.entry == "acme_app"
        assert record.manifest.id == "acme-app"
        assert record.manifest_path == str(manifest_path)
        assert record.registered is True

    def test_entry_point_v2_discovered_and_reports_unregistered(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        manifest_dir = tmp_path / "remote_pkg"
        manifest_path = _write_manifest(
            manifest_dir,
            {**BASE_MANIFEST, "backend": {"apps": ["remote_app"]}},
        )
        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch, package_points=[("remote-pkg", lambda: manifest_path)])

        records = discover_package_records()

        assert len(records) == 1
        record = records[0]
        assert record.source == "xadmin.json"
        assert record.entry == "remote-pkg"
        assert record.registered is False

    def test_manifest_without_backend_apps_reports_registered_none(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        manifest_path = _write_manifest(tmp_path / "runtime_pkg", {**BASE_MANIFEST, "backend": {"apps": []}})
        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch, package_points=[("runtime-pkg", lambda: manifest_path)])

        records = discover_package_records()

        assert len(records) == 1
        assert records[0].registered is None
        assert package_dict(records[0])["registered"] is None

    def test_entry_point_accepts_string_and_callable(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        first = _write_manifest(tmp_path / "first", {**BASE_MANIFEST, "id": "first-pkg"})
        second = _write_manifest(tmp_path / "second", {**BASE_MANIFEST, "id": "second-pkg"})
        _patch_app_configs(monkeypatch)
        _patch_entry_points(
            monkeypatch,
            package_points=[
                ("first-pkg", lambda: str(first)),
                ("second-pkg", lambda: second),
            ],
        )

        records = discover_package_records()

        assert {record.manifest.id for record in records} == {"first-pkg", "second-pkg"}

    def test_bad_entry_points_are_skipped(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        valid = _write_manifest(tmp_path / "valid", {**BASE_MANIFEST, "id": "valid-pkg"})

        def raise_import_error():
            raise ImportError("no such package")

        def raise_os_error():
            raise OSError("unreadable")

        _patch_app_configs(monkeypatch)
        _patch_entry_points(
            monkeypatch,
            package_points=[
                ("bad-import", raise_import_error),
                ("bad-os", raise_os_error),
                ("bad-value", lambda: object()),
                ("valid-pkg", lambda: valid),
            ],
        )

        records = discover_package_records()

        assert [record.manifest.id for record in records] == ["valid-pkg"]

    def test_entry_point_unexpected_exception_is_isolated_and_recorded(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        valid = _write_manifest(tmp_path / "valid", {**BASE_MANIFEST, "id": "valid-pkg"})

        def raise_custom_error():
            raise RuntimeError("broken provider config")

        _patch_app_configs(monkeypatch)
        _patch_entry_points(
            monkeypatch,
            package_points=[
                ("boom-entry", raise_custom_error),
                ("valid-pkg", lambda: valid),
            ],
        )

        records = discover_package_records()

        assert [record.manifest.id for record in records] == ["valid-pkg"]
        failures = records.problems
        assert len(failures) == 1
        assert failures[0].code == "XADM-PKG-101"
        assert "boom-entry" in failures[0].message
        assert "broken provider config" in failures[0].message

    def test_entry_point_same_manifest_path_is_deduped(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        manifest_path = _write_manifest(tmp_path / "acme_app", BASE_MANIFEST)
        _patch_app_configs(monkeypatch, _app_config("acme_app", tmp_path / "acme_app"))
        _patch_entry_points(monkeypatch, package_points=[("acme-app", lambda: manifest_path)])

        records = discover_package_records()

        assert len(records) == 1
        assert records[0].entry == "acme_app"

    def test_v1_manifest_is_not_discovered_and_warns(self, tmp_path, monkeypatch, settings, caplog):
        settings.XADMIN_APPS = []
        app_dir = tmp_path / "v1_app"
        app_dir.mkdir()
        plugin_payload = {
            "id": "v1_plugin",
            "name": "V1 Plugin",
            "version": "0.1.0",
            "apps": ["v1_app"],
            "modules": ["v1_module"],
        }
        (app_dir / "plugin.json").write_text(json.dumps(plugin_payload), encoding="utf-8")
        _patch_app_configs(monkeypatch, _app_config("v1_app", app_dir))
        _patch_entry_points(monkeypatch)

        with caplog.at_level(logging.WARNING, logger="xadmin.common.core.package.registry"):
            assert discover_package_records() == []

        notices = [record for record in caplog.records if "XADM-PKG-LEGACY-V1" in record.getMessage()]
        assert len(notices) == 1
        assert "migrate-plugin" in notices[0].getMessage()
        assert "plugin.json" in notices[0].getMessage()
        assert getattr(notices[0], "code", "") == "XADM-PKG-LEGACY-V1"
        assert "migrate-plugin" in getattr(notices[0], "migrate_command", "")

    def test_v1_entry_point_warns_with_migrate_command(self, tmp_path, monkeypatch, settings, caplog):
        settings.XADMIN_APPS = []
        app_dir = tmp_path / "v1_entry"
        app_dir.mkdir()
        plugin = app_dir / "plugin.json"
        plugin.write_text(json.dumps({"id": "v1_entry", "name": "V1", "version": "0.1.0"}), encoding="utf-8")
        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch, package_points=[("v1_provider", lambda: str(plugin))])

        with caplog.at_level(logging.WARNING, logger="xadmin.common.core.package.registry"):
            assert discover_package_records() == []

        assert any("XADM-PKG-LEGACY-V1" in record.getMessage() for record in caplog.records)

    def test_apps_without_v2_manifest_are_skipped(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        identity_dir = tmp_path / "identity"
        identity_dir.mkdir()
        _patch_app_configs(
            monkeypatch,
            _app_config("identity", identity_dir),
            _app_config("rest_framework", tmp_path / "rest_framework"),
        )
        _patch_entry_points(monkeypatch)

        assert discover_package_records() == []

    def test_v2_manifest_wins_over_same_dir_v1_plugin(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        app_dir = tmp_path / "identity"
        _write_manifest(app_dir, {**BASE_MANIFEST, "id": "identity", "backend": {"apps": ["identity"]}})
        (app_dir / "plugin.json").write_text(
            json.dumps({"id": "Identity", "name": "Identity", "version": "0.1.0", "apps": ["identity"]}),
            encoding="utf-8",
        )
        _patch_app_configs(monkeypatch, _app_config("identity", app_dir))
        _patch_entry_points(monkeypatch)

        records = discover_package_records()

        assert len(records) == 1
        assert records[0].source == "xadmin.json"
        assert records[0].manifest.id == "identity"

    def test_xadmin_apps_without_v2_manifest_produces_no_records(self, monkeypatch, settings):
        settings.XADMIN_APPS = ["ghost_app"]
        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch)

        assert discover_package_records() == []

    def test_installed_app_without_v2_manifest_produces_no_records(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = ["acme_ext"]
        app_dir = tmp_path / "acme_ext"
        app_dir.mkdir()
        _patch_app_configs(monkeypatch, _app_config("acme_ext", app_dir))
        _patch_entry_points(monkeypatch)

        assert discover_package_records() == []

    def test_broken_installed_v2_manifest_is_skipped_with_failure_detail(self, tmp_path, monkeypatch, settings):
        settings.XADMIN_APPS = []
        app_dir = tmp_path / "broken_app"
        app_dir.mkdir()
        broken_manifest = app_dir / "xadmin.json"
        broken_manifest.write_text("{not json", encoding="utf-8")
        _patch_app_configs(monkeypatch, _app_config("broken_app", app_dir))
        _patch_entry_points(monkeypatch)

        records = discover_package_records()

        assert records == []
        failures = records.problems
        assert len(failures) == 1
        assert failures[0].code == "XADM-PKG-101"
        assert failures[0].path == str(broken_manifest)
        assert str(broken_manifest) in failures[0].message

    def test_official_manifest_is_completed_with_unregistered_flag(self, tmp_path, monkeypatch, settings):
        """PROJECT_DIR/*/xadmin.json 补全未装配的官方包：仍可见但 registered=False。"""

        official_dir = tmp_path / "demo"
        manifest_path = _write_manifest(
            official_dir,
            {
                "schemaVersion": 2,
                "id": "demo",
                "name": "官方示例",
                "version": "1.0.0",
                "kind": "official",
                "backend": {
                    "apps": ["demo"],
                    "appConfigs": ["demo.apps.DemoConfig"],
                    "assembly": "xadmin-apps",
                    "order": 900,
                },
                "modules": [{"id": "demo", "name": "官方示例"}],
            },
        )
        _patch_app_configs(monkeypatch)
        _patch_entry_points(monkeypatch)

        records = discover_package_records()

        assert len(records) == 1
        record = records[0]
        assert record.source == "xadmin.json"
        assert record.entry == "demo"
        assert record.manifest.id == "demo"
        assert record.manifest.kind == "official"
        assert record.manifest_path == str(manifest_path)
        assert record.registered is False

    def test_official_manifest_supplement_dedupes_installed_app(self, tmp_path, monkeypatch, settings):
        """已由已装 app 扫描到的官方包不重复追加，registered 以已装配为准。"""

        official_dir = tmp_path / "demo"
        manifest_path = _write_manifest(
            official_dir,
            {
                "schemaVersion": 2,
                "id": "demo",
                "name": "官方示例",
                "version": "1.0.0",
                "kind": "official",
                "backend": {
                    "apps": ["demo"],
                    "appConfigs": ["demo.apps.DemoConfig"],
                    "assembly": "xadmin-apps",
                    "order": 900,
                },
            },
        )
        _patch_app_configs(monkeypatch, _app_config("demo", official_dir))
        _patch_entry_points(monkeypatch)

        records = discover_package_records()

        assert len(records) == 1
        record = records[0]
        assert record.source == "xadmin.json"
        assert record.entry == "demo"
        assert record.manifest_path == str(manifest_path)
        assert record.registered is True


def test_iter_removed_packages_is_lazy_iterator(monkeypatch, settings, tmp_path):
    from common.core.package import removed

    monkeypatch.setattr(removed, "removed_root", lambda: tmp_path / "missing")
    iterator = removed.iter_removed_packages()

    assert iter(iterator) is iterator
    assert list(iterator) == []


def test_duplicate_optional_frontend_package_reports_201():
    first = _manifest("acme_a", frontend=FrontendDeclaration(package="@acme/ui", mode="bundled"))
    second = _manifest("acme_b", frontend=FrontendDeclaration(package="@acme/ui", mode="bundled"))
    problems = validate_package_registry([_record(first), _record(second)])
    assert [p.code for p in problems] == ["XADM-PKG-201"]
    assert "frontend.package 重复：@acme/ui" in problems[0].message

    unset = [
        _record(_manifest("acme_c", frontend=FrontendDeclaration(mode="bundled"))),
        _record(_manifest("acme_d", frontend=FrontendDeclaration(mode="bundled"))),
    ]
    assert validate_package_registry(unset) == []
