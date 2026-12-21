# -*- coding: utf-8 -*-
"""官方包清单（22 个内置 app 的 xadmin.json）与清单驱动装配守护。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured

from common import contracts as core_contracts
from common.core.modules import all_module_specs, discovered_modules, official_module_specs, reset_module_state
from common.core.package import (
    ASSEMBLY_CORE,
    ASSEMBLY_DEMO_SEED,
    ASSEMBLY_MANUAL,
    ASSEMBLY_OPTIONAL,
    ASSEMBLY_XADMIN_APPS,
    OFFICIAL_PACKAGE_IDS,
    BackendDeclaration,
    PackageManifest,
    PackageManifestError,
    assemble_installed_apps,
    load_official_packages,
    official_manifest_files,
    validate_package_manifest,
)
from server.settings import apps as apps_module

REPO_ROOT = Path(__file__).resolve().parents[3]
OFFICIAL_LABELS = tuple(sorted(package.id for package in load_official_packages(REPO_ROOT)))
NO_MODULE_APPS = {"settings", "mfa", "captcha", "integrations", "demo_seed"}


def _class_name(package_id):
    return "".join(part.capitalize() for part in package_id.split("_"))


def _package(package_id, assembly, *, order=0, app_configs=None):
    default = f"{package_id}.apps.{_class_name(package_id)}Config"
    configs = tuple(app_configs) if app_configs is not None else (default,)
    return PackageManifest(
        id=package_id,
        name=package_id,
        version="1.0.0",
        kind="official",
        backend=BackendDeclaration(
            apps=(package_id,),
            app_configs=configs,
            assembly=assembly,
            order=order,
        ),
    )


def _write_manifest(directory, payload):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "xadmin.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _mini_payload(package_id, *, assembly="core", app_configs=None, order=10):
    configs = list(app_configs) if app_configs is not None else [f"{package_id}.apps.{_class_name(package_id)}Config"]
    return {
        "schemaVersion": 2,
        "id": package_id,
        "name": package_id,
        "version": "1.0.0",
        "kind": "official",
        "backend": {
            "apps": [package_id],
            "appConfigs": configs,
            "assembly": assembly,
            "order": order,
        },
    }


class TestOfficialManifests:
    @pytest.mark.parametrize("label", OFFICIAL_LABELS)
    def test_each_official_app_ships_manifest(self, label):
        packages = {package.id: package for package in load_official_packages(REPO_ROOT)}
        package = packages[label]
        path = package.root / "xadmin.json"
        assert path.is_file(), f"官方 app 缺少清单：{path}"
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["schemaVersion"] == 2
        assert payload["id"] == label
        assert payload["kind"] == "official"
        assert payload["version"] == "1.0.0"

    def test_official_allowlist_matches_all_shipped_official_packages(self):
        assert len(OFFICIAL_PACKAGE_IDS) == 22
        assert {package.id for package in load_official_packages(REPO_ROOT)} == set(OFFICIAL_PACKAGE_IDS)

    def test_loads_22_official_packages_without_problems(self):
        packages = load_official_packages(REPO_ROOT)

        assert len(packages) == 22
        assert {package.id for package in packages} == set(OFFICIAL_LABELS)
        total_modules = 0
        for package in packages:
            assert package.kind == "official"
            assert package.version == "1.0.0"
            assert package.host == ">=6.0,<7"
            assert (package.sdk_backend, package.sdk_frontend) == (">=2,<3", "^1")
            assert validate_package_manifest(package, host_version="6.0.0", sdk_backend_version="2") == []
            assert package.backend.apps == (package.id,)
            assert len(package.backend.app_configs) == len(package.backend.apps)
            assert package.frontend.package == ""
            assert package.frontend.mode == "bundled"
            assert package.frontend.i18n == ""
            assert package.frontend.contributions == ""
            expected_ext = {
                "ai": "ai",
                "approval": "approval",
                "datamask": "datamask",
                "dataset": "dataset",
                "ldap": "ldap",
                "message": "message",
                "open_platform": "open_platform",
                "ops_monitor": "ops_monitor",
                "plugin_market": "plugin_market",
            }.get(package.id, "")
            assert package.frontend.extensions == expected_ext
            total_modules += len(package.modules)
        assert total_modules == 26
        empty = {package.id for package in packages if not package.modules}
        assert empty == NO_MODULE_APPS

    def test_official_frontend_packages_and_module_claims_are_unique(self):
        packages = load_official_packages(REPO_ROOT)
        # 占位 -ui 包名已清理：frontend.package 可选且官方清单均不声明
        payloads = [json.loads((package.root / "xadmin.json").read_text(encoding="utf-8")) for package in packages]
        assert all("package" not in (payload.get("frontend") or {}) for payload in payloads)
        package_names = [package.frontend.package for package in packages]
        assert package_names == [""] * 22
        namespaces: list[str] = []
        claimed_modules = set()
        for package in packages:
            for module in package.modules:
                claims = module.frontend
                if claims.views or claims.api or claims.i18n:
                    claimed_modules.add(module.id)
                namespaces.extend(claims.i18n)
        assert claimed_modules == {
            "demo",
            "devtools",
            "task_center",
        }
        assert len(namespaces) == 7
        assert len(namespaces) == len(set(namespaces))

    def test_official_extension_packages_menu_components_match_extension_dir(self):
        client_root = REPO_ROOT.parent / "xadmin-client"
        client_exists = client_root.is_dir()
        checked = 0
        for package in load_official_packages(REPO_ROOT):
            extension = package.frontend.extensions.strip()
            if not extension:
                continue
            seed_file = package.root / "seeds" / "menu.json"
            assert seed_file.is_file(), package.id
            rows = json.loads(seed_file.read_text(encoding="utf-8"))
            pages = [
                row["fields"]
                for row in rows
                if row.get("model") == "system.menu"
                and row.get("fields", {}).get("menu_type") == 1
                and row.get("fields", {}).get("component")
            ]
            assert pages, package.id
            prefix = f"extensions/{extension}/"
            for fields in pages:
                component = str(fields["component"])
                assert component.startswith(prefix), (package.id, fields.get("name"), component)
                checked += 1
                if not client_exists:
                    continue
                remainder = component[len(prefix) :]
                base = client_root / "src" / "extensions" / extension / remainder
                candidates = (
                    base,
                    base.with_suffix(".vue"),
                    base.with_suffix(".tsx"),
                    base / "index.vue",
                    base / "index.tsx",
                )
                assert any(candidate.is_file() for candidate in candidates), (
                    package.id,
                    fields.get("name"),
                    component,
                )
        assert checked >= 1

    def test_official_claims_match_client_module_manifest_when_present(self):
        client_manifest = REPO_ROOT.parent / "xadmin-client" / "src" / "modules" / "manifest.json"
        if not client_manifest.is_file():
            pytest.skip("未检出 xadmin-client，跳过跨仓前端模块清单核对")
        rows = sorted(
            (module for package in load_official_packages(REPO_ROOT) for module in package.modules),
            key=lambda item: item.id,
        )
        expected = {
            "schemaVersion": 1,
            "packages": {},
            "modules": [],
            "ownership": {"views": {}, "api": {}, "i18n": {}},
        }
        # 前端清单保留「官方包 → 模块」归属（VITE_PACKAGE_DISABLE 按包展开禁用模块的依据）
        for package in sorted(load_official_packages(REPO_ROOT), key=lambda item: item.id):
            expected["packages"][package.id] = {
                "assembly": package.backend.assembly,
                "modules": sorted(module.id for module in package.modules),
            }
        for module in rows:
            expected["modules"].append({"id": module.id, "level": module.level, "depends": sorted(module.depends)})
            for kind in ("views", "api", "i18n"):
                values = getattr(module.frontend, kind)
                if values:
                    expected["ownership"][kind][module.id] = list(values)
        actual = json.loads(client_manifest.read_text(encoding="utf-8"))
        assert actual == expected

    def test_backend_metadata_assembly_rules(self):
        packages = {package.id: package for package in load_official_packages(REPO_ROOT)}
        assert len(packages) == 22
        core_configs = []
        non_core = {}
        app_config_names = {
            "ops_monitor": "ops_monitor.apps.OpsConfig",
        }
        for package_id, package in packages.items():
            assert package.backend.apps == (package.id,), package_id
            expected_config = app_config_names.get(package_id, f"{package.id}.apps.{_class_name(package.id)}Config")
            assert package.backend.app_configs == (expected_config,), package_id
            if package.backend.assembly == ASSEMBLY_CORE:
                core_configs.append((package.backend.order, package.id, package.backend.app_configs[0]))
            else:
                non_core[package_id] = package.backend.assembly
        assert len(core_configs) == 10
        assert non_core == {
            "ai": ASSEMBLY_OPTIONAL,
            "approval": ASSEMBLY_OPTIONAL,
            "dataset": ASSEMBLY_OPTIONAL,
            "integrations": ASSEMBLY_OPTIONAL,
            "message": ASSEMBLY_OPTIONAL,
            "open_platform": ASSEMBLY_OPTIONAL,
            "plugin_market": ASSEMBLY_OPTIONAL,
            "ldap": ASSEMBLY_OPTIONAL,
            "ops_monitor": ASSEMBLY_OPTIONAL,
            "datamask": ASSEMBLY_OPTIONAL,
            "demo": ASSEMBLY_XADMIN_APPS,
            "demo_seed": ASSEMBLY_DEMO_SEED,
        }
        core_configs.sort()
        assert [item[1] for item in core_configs] == [
            "identity",
            "file",
            "audit",
            "task",
            "system",
            "settings",
            "mfa",
            "notifications",
            "captcha",
            "devtools",
        ]

    def test_seeds_declared_only_when_seed_manifest_exists(self):
        for package in load_official_packages(REPO_ROOT):
            has_seeds = (package.root / "seeds" / "manifest.json").is_file()
            assert package.seeds == (("seeds",) if has_seeds else ()), package.id

    def test_contract_provides_match_provider_module_ownership(self):
        expected: dict[str, set[str]] = {}
        for name, (module_path, _reason) in core_contracts._CONTRACT_PROVIDERS.items():
            expected.setdefault(module_path.split(".", 1)[0], set()).add(name)
        # 包间契约（不经 common 消费）：提供方包清单声明，消费方经 contracts.requires 协商（如插件市场经 devtools 契约调用宿主）
        package_contracts = {"devtools": {"plugin_runtime_admin"}}
        for package in load_official_packages(REPO_ROOT):
            names = {ref.name for ref in package.contracts.provides}
            assert names == expected.get(package.id, set()) | package_contracts.get(package.id, set()), package.id
            assert all(ref.version == "1" for ref in package.contracts.provides)


class TestModuleManifestSource:
    def test_official_module_specs_follow_manifest_order_and_fields(self):
        reset_module_state()
        try:
            specs = official_module_specs()
            packages = sorted(
                load_official_packages(REPO_ROOT),
                key=lambda item: (item.backend.order, item.id),
            )
            expected_ids = [module.id for package in packages for module in package.modules]
            assert [spec.id for spec in specs] == expected_ids
            assert len(specs) == len(set(expected_ids)) == 26
            by_id = {spec.id: spec for spec in specs}
            demo = by_id["demo"]
            assert demo.label == "官方示例（图书管理）"
            assert demo.level == "optional"
            assert demo.menus == ("DemoBook",)
            assert demo.routes == ("^/api/demo/",)
            assert demo.note.startswith("演示数据与「示例-自动下架书籍」")
        finally:
            reset_module_state()

    def test_official_module_specs_fall_back_to_project_scan_or_empty(self, tmp_path, monkeypatch, settings):
        from django.apps import apps as django_apps

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [])
        settings.PROJECT_DIR = str(tmp_path)
        reset_module_state()
        try:
            assert official_module_specs() == ()
        finally:
            reset_module_state()

        settings.PROJECT_DIR = str(REPO_ROOT)
        reset_module_state()
        try:
            assert len(official_module_specs()) == 26
        finally:
            reset_module_state()

    def test_all_module_specs_uses_manifest_without_duplicates(self):
        reset_module_state()
        try:
            specs = all_module_specs()
            ids = [spec.id for spec in specs]
            assert len(ids) == len(set(ids)) == 26
            assert "demo" in ids
        finally:
            reset_module_state()

    def test_third_party_v2_manifest_modules_are_loaded(self, tmp_path, monkeypatch):
        from django.apps import apps as django_apps

        app_dir = tmp_path / "acme_ext"
        _write_manifest(
            app_dir,
            {
                "schemaVersion": 2,
                "id": "acme-ext",
                "name": "Acme Ext",
                "version": "0.1.0",
                "kind": "third-party",
                "backend": {
                    "apps": ["acme_ext"],
                    "appConfigs": ["acme_ext.apps.AcmeExtConfig"],
                    "assembly": "manual",
                },
                "modules": [
                    {
                        "id": "acme_mod",
                        "name": "扩展模块",
                        "level": "optional",
                        "routes": ["^/api/acme/"],
                        "owner": "acme_ext",
                        "note": "扩展说明",
                    }
                ],
            },
        )

        class _AppConfig:
            name = "acme_ext"
            label = "acme_ext"
            path = str(app_dir)

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])
        reset_module_state()
        try:
            specs = {spec.id: spec for spec in all_module_specs()}
        finally:
            reset_module_state()

        module = specs["acme_mod"]
        assert module.label == "扩展模块"
        assert module.routes == ("^/api/acme/",)
        assert module.owner == "acme_ext"
        assert module.note == "扩展说明"

    def test_spoofed_official_kind_third_party_manifest_is_discovered_as_third_party(self, tmp_path, monkeypatch):
        from django.apps import apps as django_apps

        app_dir = tmp_path / "acme_ext"
        _write_manifest(
            app_dir,
            {
                "schemaVersion": 2,
                "id": "acme-ext",
                "name": "Acme Ext",
                "version": "0.1.0",
                "kind": "official",
                "backend": {
                    "apps": ["acme_ext"],
                    "appConfigs": ["acme_ext.apps.AcmeExtConfig"],
                    "assembly": "manual",
                },
                "modules": [
                    {
                        "id": "acme_spoofed_mod",
                        "name": "伪装官方模块",
                        "level": "optional",
                        "routes": ["^/api/acme/"],
                        "owner": "acme_ext",
                    }
                ],
            },
        )

        class _AppConfig:
            name = "acme_ext"
            label = "acme_ext"
            path = str(app_dir)

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])
        reset_module_state()
        try:
            official_ids = {spec.id for spec in official_module_specs()}
            discovered_ids = {spec.id for spec in discovered_modules()}
        finally:
            reset_module_state()

        assert "acme_spoofed_mod" not in official_ids
        assert "acme_spoofed_mod" in discovered_ids

    def test_official_id_spoofing_third_party_app_is_not_counted_as_official(self, tmp_path, monkeypatch):
        """第三方 app 伪造官方 id + kind=official：不得进入官方模块清单，按第三方模块发现。"""

        from django.apps import apps as django_apps

        app_dir = tmp_path / "acme_system"
        _write_manifest(
            app_dir,
            {
                "schemaVersion": 2,
                "id": "system",
                "name": "伪装系统",
                "version": "1.0.0",
                "kind": "official",
                "backend": {
                    "apps": ["acme_system"],
                    "appConfigs": ["acme_system.apps.AcmeSystemConfig"],
                    "assembly": "manual",
                },
                "modules": [
                    {
                        "id": "acme_spoofed_system_mod",
                        "name": "伪装官方模块",
                        "level": "optional",
                        "routes": ["^/api/acme/"],
                        "owner": "acme_system",
                    }
                ],
            },
        )

        class _AppConfig:
            name = "acme_system"
            label = "acme_system"
            path = str(app_dir)

        monkeypatch.setattr(django_apps, "get_app_configs", lambda: [_AppConfig()])
        reset_module_state()
        try:
            official_ids = {spec.id for spec in official_module_specs()}
            discovered_ids = {spec.id for spec in discovered_modules()}
        finally:
            reset_module_state()

        assert "acme_spoofed_system_mod" not in official_ids
        assert "acme_spoofed_system_mod" in discovered_ids


class TestAssemblyRules:
    def test_core_packages_sorted_by_order_then_id(self):
        packages = [
            _package("late", ASSEMBLY_CORE, order=30),
            _package("beta", ASSEMBLY_CORE, order=10),
            _package("alpha", ASSEMBLY_CORE, order=10),
            _package("demo", ASSEMBLY_XADMIN_APPS, order=1),
            _package("legacy", ASSEMBLY_MANUAL, order=0),
        ]

        result = assemble_installed_apps(packages, [])

        assert result.core_app_configs == (
            "alpha.apps.AlphaConfig",
            "beta.apps.BetaConfig",
            "late.apps.LateConfig",
        )
        assert result.xadmin_app_configs == ()
        assert result.demo_seed_app_configs == ()

    def test_xadmin_apps_replaces_official_label_and_passes_third_party(self):
        packages = [_package("demo", ASSEMBLY_XADMIN_APPS, order=900)]

        result = assemble_installed_apps(
            packages,
            ["demo", "my_ext", "demo.apps.DemoConfig"],
            debug=False,
            debug_dev=False,
        )

        assert result.xadmin_app_configs == (
            "demo.apps.DemoConfig",
            "my_ext",
            "demo.apps.DemoConfig",
        )

    @pytest.mark.parametrize(
        ("xadmin_apps", "debug", "debug_dev"),
        [
            (["demo"], False, False),
            (["demo.apps.DemoConfig"], False, False),
            ([], True, False),
            ([], False, True),
            (["demo"], True, True),
        ],
    )
    def test_demo_seed_condition_enabled(self, xadmin_apps, debug, debug_dev):
        packages = [
            _package("demo", ASSEMBLY_XADMIN_APPS, order=900),
            _package("demo_seed", ASSEMBLY_DEMO_SEED, order=910),
        ]

        result = assemble_installed_apps(packages, xadmin_apps, debug=debug, debug_dev=debug_dev)

        assert result.demo_seed_app_configs == ("demo_seed.apps.DemoSeedConfig",)

    def test_demo_seed_auto_switch_keeps_explicit_demo_and_records_source(self):
        packages = [
            _package("demo", ASSEMBLY_XADMIN_APPS, order=900),
            _package("demo_seed", ASSEMBLY_DEMO_SEED, order=910),
        ]

        disabled = assemble_installed_apps(packages, [], debug=True, auto_demo_seed=False)
        assert disabled.demo_seed_app_configs == ()
        assert disabled.demo_seed_source == ""

        explicit = assemble_installed_apps(packages, ["demo"], auto_demo_seed=False)
        assert explicit.demo_seed_app_configs == ("demo_seed.apps.DemoSeedConfig",)
        assert explicit.demo_seed_source == "explicit"

        implicit = assemble_installed_apps(packages, [], debug=True)
        assert implicit.demo_seed_app_configs == ("demo_seed.apps.DemoSeedConfig",)
        assert implicit.demo_seed_source == "debug"

    def test_demo_seed_condition_disabled(self):
        packages = [
            _package("demo", ASSEMBLY_XADMIN_APPS, order=900),
            _package("demo_seed", ASSEMBLY_DEMO_SEED, order=910),
        ]

        result = assemble_installed_apps(packages, ["my_ext"], debug=False, debug_dev=False)

        assert result.demo_seed_app_configs == ()

    def test_package_without_app_configs_fails_fast(self):
        packages = [_package("broken", ASSEMBLY_CORE, app_configs=())]

        with pytest.raises(PackageManifestError) as exc_info:
            assemble_installed_apps(packages, [])

        assert exc_info.value.code == "XADM-PKG-103"

    def test_manual_third_party_manifest_keeps_xadmin_apps_entries(self):
        third_party = PackageManifest(
            id="thirdparty_notes",
            name="Third Party Notes",
            version="1.0.0",
            kind="official",
            backend=BackendDeclaration(
                apps=("thirdparty_notes",),
                app_configs=(),
                assembly=ASSEMBLY_MANUAL,
                order=0,
            ),
        )

        result = assemble_installed_apps(
            [third_party],
            ["thirdparty_notes", "thirdparty_notes.apps.NotesConfig"],
        )

        assert result.xadmin_app_configs == ("thirdparty_notes", "thirdparty_notes.apps.NotesConfig")

    def test_manual_official_package_without_app_configs_keeps_entry(self):
        package = PackageManifest(
            id="demo",
            name="demo",
            version="1.0.0",
            kind="official",
            backend=BackendDeclaration(
                apps=("demo",),
                app_configs=(),
                assembly=ASSEMBLY_MANUAL,
                order=0,
            ),
        )

        result = assemble_installed_apps([package], ["demo"])

        assert result.xadmin_app_configs == ("demo",)


class TestOfficialManifestLoading:
    def test_missing_manifests_raise_101(self, tmp_path):
        with pytest.raises(PackageManifestError) as exc_info:
            load_official_packages(tmp_path)

        assert exc_info.value.code == "XADM-PKG-101"

    def test_tampered_manifest_fails_with_path_and_code(self, tmp_path):
        path = _write_manifest(tmp_path / "demo", _mini_payload("demo", assembly="bogus"))

        with pytest.raises(PackageManifestError) as exc_info:
            load_official_packages(tmp_path)

        assert exc_info.value.code == "XADM-PKG-102"
        assert str(path) in str(exc_info.value)

    def test_missing_app_configs_fails_with_103(self, tmp_path):
        path = _write_manifest(
            tmp_path / "broken",
            _mini_payload("broken", assembly=ASSEMBLY_CORE, app_configs=[]),
        )

        with pytest.raises(PackageManifestError) as exc_info:
            load_official_packages(tmp_path, official_ids={"broken"})

        assert exc_info.value.code == "XADM-PKG-103"
        assert str(path) in str(exc_info.value)

    def test_official_manifest_files_skip_third_party_project_root_entries(self, tmp_path):
        _write_manifest(tmp_path / "thirdparty_notes", _mini_payload("thirdparty_notes"))

        assert official_manifest_files(tmp_path) == ()

    def test_official_manifest_files_keep_allowlisted_workspace_member(self, tmp_path):
        path = _write_manifest(tmp_path / "packages" / "xadmin-ai" / "ai", _mini_payload("ai"))

        assert official_manifest_files(tmp_path) == (path,)

    def test_load_official_packages_ignores_unlisted_project_root_manifest(self, tmp_path):
        _write_manifest(tmp_path / "thirdparty_notes", _mini_payload("thirdparty_notes"))

        with pytest.raises(PackageManifestError) as exc_info:
            load_official_packages(tmp_path)

        assert exc_info.value.code == "XADM-PKG-101"

    def test_load_official_packages_supports_explicit_official_ids(self, tmp_path):
        _write_manifest(tmp_path / "custom_pkg", _mini_payload("custom_pkg"))

        packages = load_official_packages(tmp_path, official_ids={"custom_pkg"})

        assert [package.id for package in packages] == ["custom_pkg"]

    def test_load_official_packages_rejects_unlisted_id_in_official_directory(self, tmp_path):
        path = _write_manifest(tmp_path / "demo", _mini_payload("evil"))

        with pytest.raises(PackageManifestError) as exc_info:
            load_official_packages(tmp_path)

        assert exc_info.value.code == "XADM-PKG-102"
        assert str(path) in str(exc_info.value)

    def test_build_installed_apps_fail_fast_on_broken_project_dir(self, tmp_path, monkeypatch):
        path = _write_manifest(tmp_path / "demo", _mini_payload("demo", assembly="bogus"))
        monkeypatch.setattr(apps_module, "PROJECT_DIR", str(tmp_path))

        with pytest.raises(ImproperlyConfigured) as exc_info:
            apps_module.build_installed_apps([])

        message = str(exc_info.value)
        assert "XADM-PKG-102" in message
        assert str(path) in message

    def test_build_installed_apps_matches_assembly_snapshot(self, monkeypatch):
        stub = SimpleNamespace(DEBUG=False, DEBUG_DEV=False)
        monkeypatch.setattr(apps_module, "CONFIG", stub)
        packages = load_official_packages(REPO_ROOT)

        for xadmin_apps in ([], ["demo"], ["my_ext"]):
            installed = apps_module.build_installed_apps(xadmin_apps)
            assembly = assemble_installed_apps(packages, xadmin_apps, debug=False, debug_dev=False)
            core_start = installed.index("django.contrib.staticfiles") + 1
            assert tuple(installed[core_start : core_start + len(assembly.core_app_configs)]) == (
                assembly.core_app_configs
            )
            xadmin_at = installed.index("common.apps.CommonConfig")
            expected_tail = (*assembly.xadmin_app_configs, *assembly.demo_seed_app_configs)
            assert tuple(installed[xadmin_at - len(expected_tail) : xadmin_at]) == expected_tail
