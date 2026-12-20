# -*- coding: utf-8 -*-
"""统一包清单（xadmin.json）加载 / 序列化 / 字段校验守护。"""

import json

import pytest

from common.core.package import (
    ASSEMBLY_CORE,
    ASSEMBLY_MANUAL,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    ModuleFrontendDeclaration,
    PackageManifest,
    PackageManifestError,
    RuntimeDeclaration,
    RuntimeSeedDeclaration,
    SandboxDeclaration,
    load_package_manifest,
    manifest_to_dict,
    validate_package_manifest,
)

FULL_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-crm",
    "name": "Acme CRM",
    "version": "0.1.0",
    "kind": "third-party",
    "description": "示例全栈插件",
    "host": ">=5.1,<6",
    "sdk": {"backend": ">=1,<2", "frontend": "^1"},
    "requires": ["xadmin-core>=5.1,<6"],
    "contracts": {
        "provides": [{"name": "acme.crm", "version": "1"}],
        "requires": [{"name": "Menu", "version": "1"}],
    },
    "modules": [
        {
            "id": "acme_crm",
            "name": "CRM",
            "level": "optional",
            "depends": ["core_rbac"],
            "routes": ["^/api/acme-crm/"],
            "ws": ["^/ws/acme-crm/"],
            "tasks": ["acme.crm.sync"],
            "menus": ["AcmeCustomer"],
            "permissions": ["api/acme-crm"],
            "owner": "acme_crm",
            "note": "CRM 模块说明",
            "frontend": {
                "views": ["acme/**", "shared/acme.vue"],
                "api": ["acme.ts"],
                "i18n": ["acmeCrm"],
            },
        }
    ],
    "backend": {
        "apps": ["acme_crm"],
        "settingsSchema": "backend/settings.json",
        "appConfigs": ["acme_crm.apps.AcmeConfig"],
        "assembly": "core",
        "order": 7,
    },
    "frontend": {
        "package": "@acme/crm-ui",
        "mode": "bundled",
        "i18n": "acmeCrm",
        "contributions": "frontend/contributions.json",
        "extensions": "acme-crm",
    },
    "seeds": ["seeds"],
    "data": {"retention": "keep-on-disable", "purge": "explicit"},
}


def _write_manifest(directory, payload, name=MANIFEST_FILENAME):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")
    return directory


def _minimal(**overrides):
    payload = {
        "schemaVersion": 2,
        "id": "acme-crm",
        "name": "Acme CRM",
        "version": "0.1.0",
    }
    payload.update(overrides)
    return payload


def _manifest(**overrides):
    fields = {
        "id": "acme-crm",
        "name": "Acme CRM",
        "version": "0.1.0",
        "sdk_backend": ">=1,<2",
        "backend": BackendDeclaration(apps=("acme_crm",)),
        "frontend": FrontendDeclaration(mode="bundled", extensions="acme-crm"),
        "data": DataDeclaration(),
        "contracts": ContractsDeclaration(
            provides=(ContractRef("acme.crm", "1"),),
            requires=(ContractRef("Menu", "1"),),
        ),
        "modules": (ModuleDeclaration(id="acme_crm", name="CRM", depends=(), owner="acme_crm"),),
    }
    fields.update(overrides)
    return PackageManifest(**fields)


def _codes(problems):
    return [problem.code for problem in problems]


class TestLoadPackageManifest:
    def test_loads_manifest_directory_and_file(self, tmp_path):
        directory = _write_manifest(tmp_path / "acme_crm", FULL_MANIFEST)

        from_dir = load_package_manifest(directory)
        from_file = load_package_manifest(directory / MANIFEST_FILENAME)

        assert from_dir == from_file
        assert from_dir.id == "acme-crm"
        assert from_dir.name == "Acme CRM"
        assert from_dir.version == "0.1.0"
        assert from_dir.kind == "third-party"
        assert from_dir.description == "示例全栈插件"
        assert from_dir.host == ">=5.1,<6"
        assert (from_dir.sdk_backend, from_dir.sdk_frontend) == (">=1,<2", "^1")
        assert from_dir.requires == ("xadmin-core>=5.1,<6",)
        assert from_dir.contracts.provides == (ContractRef("acme.crm", "1"),)
        assert from_dir.contracts.requires == (ContractRef("Menu", "1"),)
        module = from_dir.modules[0]
        assert (module.id, module.name, module.level, module.owner) == ("acme_crm", "CRM", "optional", "acme_crm")
        assert module.depends == ("core_rbac",)
        assert module.routes == ("^/api/acme-crm/",)
        assert module.ws == ("^/ws/acme-crm/",)
        assert module.tasks == ("acme.crm.sync",)
        assert module.menus == ("AcmeCustomer",)
        assert module.permissions == ("api/acme-crm",)
        assert module.note == "CRM 模块说明"
        assert module.frontend == ModuleFrontendDeclaration(
            views=("acme/**", "shared/acme.vue"),
            api=("acme.ts",),
            i18n=("acmeCrm",),
        )
        assert from_dir.backend == BackendDeclaration(
            apps=("acme_crm",),
            settings_schema="backend/settings.json",
            app_configs=("acme_crm.apps.AcmeConfig",),
            assembly=ASSEMBLY_CORE,
            order=7,
        )
        assert from_dir.frontend == FrontendDeclaration(
            package="@acme/crm-ui",
            mode="bundled",
            i18n="acmeCrm",
            contributions="frontend/contributions.json",
            extensions="acme-crm",
        )
        assert from_dir.seeds == ("seeds",)
        assert from_dir.data == DataDeclaration()
        assert from_dir.root == directory

    def test_loads_distribution_root_with_single_nested_manifest(self, tmp_path):
        root = tmp_path / "dist_root"
        package_dir = _write_manifest(root / "acme_pkg", _minimal())
        (root / "pyproject.toml").write_text("[project]\nname='acme'\n", encoding="utf-8")

        manifest = load_package_manifest(root)

        assert manifest.id == "acme-crm"
        assert manifest.root == package_dir

    def test_ambiguous_nested_manifests_raise_101(self, tmp_path):
        _write_manifest(tmp_path / "first", _minimal())
        _write_manifest(tmp_path / "second", _minimal())

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(tmp_path)

        assert exc_info.value.code == "XADM-PKG-101"

    def test_missing_path_raises_101(self, tmp_path):
        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(tmp_path / "missing")

        assert exc_info.value.code == "XADM-PKG-101"

    def test_directory_without_manifest_raises_101(self, tmp_path):
        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(tmp_path)

        assert exc_info.value.code == "XADM-PKG-101"

    def test_broken_json_raises_101(self, tmp_path):
        directory = tmp_path / "broken"
        directory.mkdir()
        (directory / MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-101"

    def test_non_object_json_raises_102(self, tmp_path):
        directory = tmp_path / "list"
        directory.mkdir()
        (directory / MANIFEST_FILENAME).write_text("[]", encoding="utf-8")

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize("field", ["schemaVersion", "id", "name", "version"])
    def test_missing_required_field_raises_102(self, tmp_path, field):
        payload = _minimal()
        payload.pop(field)
        directory = _write_manifest(tmp_path / field, payload)

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("schemaVersion", "2"),
            ("schemaVersion", True),
            ("id", 123),
            ("name", ["Acme"]),
            ("kind", 1),
            ("sdk", []),
            ("requires", "xadmin-core"),
            ("requires", [1]),
            ("modules", "acme"),
            ("backend", {"apps": "acme_crm"}),
            ("frontend", {"mode": 1}),
            ("seeds", "seeds"),
            ("data", []),
            ("contracts", {"provides": "acme.crm"}),
        ],
    )
    def test_wrong_field_types_raise_102(self, tmp_path, field, value):
        directory = _write_manifest(tmp_path / "typed", _minimal(**{field: value}))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize("version", [1, 3, "2"])
    def test_unsupported_schema_version_raises_102(self, tmp_path, version):
        directory = _write_manifest(tmp_path / "schema", _minimal(schemaVersion=version))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    def test_unknown_top_level_field_raises_102(self, tmp_path):
        directory = _write_manifest(tmp_path / "top", _minimal(extra="nope"))

        with pytest.raises(PackageManifestError, match="未知字段") as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize(
        "payload",
        [
            _minimal(sdk={"backend": ">=1", "other": "x"}),
            _minimal(contracts={"provides": [], "other": []}),
            _minimal(contracts={"provides": [{"name": "acme.crm", "extra": 1}]}),
            _minimal(modules=[{"id": "acme_crm", "other": 1}]),
            _minimal(modules=[{"id": "acme_crm", "frontend": {"views": ["acme/**"], "other": 1}}]),
            _minimal(backend={"apps": ["acme_crm"], "other": 1}),
            _minimal(frontend={"mode": "bundled", "other": 1}),
            _minimal(data={"retention": "keep-on-disable", "other": 1}),
        ],
    )
    def test_unknown_nested_field_raises_102(self, tmp_path, payload):
        directory = _write_manifest(tmp_path / "nested", payload)

        with pytest.raises(PackageManifestError, match="未知字段") as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize(
        "payload",
        [
            _minimal(modules=[{"id": "acme_crm", "note": 1}]),
            _minimal(modules=[{"id": "acme_crm", "frontend": []}]),
            _minimal(modules=[{"id": "acme_crm", "frontend": {"views": "acme/**"}}]),
            _minimal(modules=[{"id": "acme_crm", "frontend": {"i18n": [1]}}]),
            _minimal(backend={"apps": ["acme_crm"], "appConfigs": "acme_crm.apps.AcmeConfig"}),
            _minimal(backend={"apps": ["acme_crm"], "appConfigs": [1]}),
            _minimal(backend={"apps": ["acme_crm"], "assembly": "bogus"}),
            _minimal(backend={"apps": ["acme_crm"], "assembly": 1}),
            _minimal(backend={"apps": ["acme_crm"], "order": "1"}),
            _minimal(backend={"apps": ["acme_crm"], "order": True}),
            _minimal(backend={"apps": ["acme_crm"], "order": -1}),
        ],
    )
    def test_invalid_new_field_values_raise_102(self, tmp_path, payload):
        directory = _write_manifest(tmp_path / "invalid_new", payload)

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize(
        "backend",
        [
            {"apps": ["acme_crm"], "appConfigs": ["bad"], "assembly": "core"},
            {"apps": ["acme_crm"], "appConfigs": ["Acme.apps.AcmeConfig"], "assembly": "core"},
            {"apps": ["acme_crm"], "appConfigs": ["bad"], "assembly": "manual"},
            {"apps": ["acme_crm", "acme_extra"], "appConfigs": ["acme_crm.apps.AcmeConfig"], "assembly": "core"},
        ],
    )
    def test_invalid_app_configs_raise_103(self, tmp_path, backend):
        directory = _write_manifest(tmp_path / "invalid_app_configs", _minimal(backend=backend))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-103"

    def test_defaults_are_applied(self, tmp_path):
        payload = _minimal(
            modules=[{"id": "acme_core"}],
            contracts={"provides": [{"name": "acme.core"}]},
        )
        directory = _write_manifest(tmp_path / "defaults", payload)

        manifest = load_package_manifest(directory)

        assert manifest.schema_version == MANIFEST_SCHEMA_VERSION == 2
        assert manifest.kind == "third-party"
        assert manifest.description == ""
        assert manifest.host == ""
        assert (manifest.sdk_backend, manifest.sdk_frontend) == ("", "")
        assert manifest.requires == ()
        assert manifest.contracts.provides == (ContractRef("acme.core", "1"),)
        assert manifest.contracts.requires == ()
        module = manifest.modules[0]
        assert module.name == "acme_core"
        assert module.level == "optional"
        assert module.owner == ""
        assert module.note == ""
        assert module.frontend == ModuleFrontendDeclaration()
        assert manifest.backend == BackendDeclaration()
        assert manifest.backend.app_configs == ()
        assert manifest.backend.assembly == ASSEMBLY_MANUAL
        assert manifest.backend.order == 0
        assert manifest.frontend == FrontendDeclaration()
        assert manifest.seeds == ()
        assert manifest.data == DataDeclaration()


class TestManifestToDict:
    def test_round_trips_camel_case_without_root(self, tmp_path):
        directory = _write_manifest(tmp_path / "acme_crm", FULL_MANIFEST)
        manifest = load_package_manifest(directory)

        data = manifest_to_dict(manifest)

        assert data == FULL_MANIFEST
        assert "root" not in data
        assert "schema_version" not in data
        assert data["sdk"] == {"backend": ">=1,<2", "frontend": "^1"}
        assert data["backend"]["settingsSchema"] == "backend/settings.json"
        assert data["backend"]["appConfigs"] == ["acme_crm.apps.AcmeConfig"]
        assert data["backend"]["assembly"] == "core"
        assert data["backend"]["order"] == 7
        assert data["contracts"]["provides"] == [{"name": "acme.crm", "version": "1"}]
        assert data["modules"][0]["owner"] == "acme_crm"
        assert data["modules"][0]["note"] == "CRM 模块说明"
        assert data["modules"][0]["frontend"] == {
            "views": ["acme/**", "shared/acme.vue"],
            "api": ["acme.ts"],
            "i18n": ["acmeCrm"],
        }

    def test_module_without_frontend_claims_omits_frontend_key(self):
        manifest = _manifest()
        data = manifest_to_dict(manifest)
        assert "frontend" not in data["modules"][0]


class TestValidatePackageManifest:
    def test_valid_manifest_has_no_problem(self):
        assert validate_package_manifest(_manifest(), host_version="5.1.1", sdk_backend_version="1") == []

    def test_empty_version_args_skip_compatibility_checks(self):
        manifest = _manifest(host=">=9,<10", sdk_backend=">=2,<3")
        assert validate_package_manifest(manifest) == []

    def test_bad_identity_fields_report_103(self):
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(id="Acme")))
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(version="not-a-version")))
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(kind="internal")))
        assert "XADM-PKG-103" in _codes(
            validate_package_manifest(_manifest(backend=BackendDeclaration(apps=("Bad-App",))))
        )
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(host=">=5.1,<")))

    def test_bad_sdk_frontend_charset_reports_103(self):
        problems = validate_package_manifest(_manifest(sdk_frontend="latest"))
        assert "XADM-PKG-103" in _codes(problems)

    def test_host_and_sdk_mismatch_report_206(self):
        problems = validate_package_manifest(_manifest(host=">=6,<7"), host_version="5.1.1")
        assert "XADM-PKG-206" in _codes(problems)
        problems = validate_package_manifest(_manifest(sdk_backend=">=2,<3"), sdk_backend_version="1")
        assert "XADM-PKG-206" in _codes(problems)

    def test_matching_host_and_sdk_report_no_206(self):
        manifest = _manifest(host=">=5.1,<6", sdk_backend=">=1,<2")
        problems = validate_package_manifest(manifest, host_version="5.1.1", sdk_backend_version="1")
        assert "XADM-PKG-206" not in _codes(problems)

    def test_invalid_module_declarations_report_104(self):
        assert "XADM-PKG-104" in _codes(
            validate_package_manifest(_manifest(modules=(ModuleDeclaration(id="Bad-Module"),)))
        )
        duplicate = (
            ModuleDeclaration(id="acme_crm"),
            ModuleDeclaration(id="acme_crm"),
        )
        assert "XADM-PKG-104" in _codes(validate_package_manifest(_manifest(modules=duplicate)))
        assert "XADM-PKG-104" in _codes(
            validate_package_manifest(_manifest(modules=(ModuleDeclaration(id="acme_crm", level="weird"),)))
        )
        assert "XADM-PKG-104" in _codes(
            validate_package_manifest(_manifest(modules=(ModuleDeclaration(id="acme_crm", depends=("Bad-Dep",)),)))
        )

    @pytest.mark.parametrize("field", ["routes", "ws"])
    def test_uncompilable_module_route_regex_reports_212(self, field):
        module = ModuleDeclaration(id="acme_crm", **{field: ("^/api/acme/[",)})
        manifest = _manifest(modules=(module,))

        problems = validate_package_manifest(manifest)

        regex_problems = [problem for problem in problems if problem.code == "XADM-PKG-212"]
        assert len(regex_problems) == 1
        assert regex_problems[0].module == "acme_crm"
        assert "^/api/acme/[" in regex_problems[0].message
        assert field in regex_problems[0].message

    def test_compilable_module_route_regex_passes(self):
        module = ModuleDeclaration(
            id="acme_crm",
            routes=("^/api/acme-crm/",),
            ws=("^/ws/acme-crm/$",),
        )
        manifest = _manifest(modules=(module,))

        assert "XADM-PKG-212" not in _codes(validate_package_manifest(manifest))

    @pytest.mark.parametrize(
        "manifest",
        [
            _manifest(backend=BackendDeclaration(apps=("acme_crm",), settings_schema="/etc/settings.json")),
            _manifest(backend=BackendDeclaration(apps=("acme_crm",), settings_schema="../escape.json")),
            _manifest(frontend=FrontendDeclaration(contributions="/tmp/contrib.json")),
            _manifest(frontend=FrontendDeclaration(extensions="../outside")),
            _manifest(frontend=FrontendDeclaration(extensions="C:/outside")),
            _manifest(seeds=("/abs/seeds",)),
            _manifest(seeds=("seeds/../escape",)),
        ],
    )
    def test_unsafe_paths_report_105(self, manifest):
        assert "XADM-PKG-105" in _codes(validate_package_manifest(manifest))

    def test_empty_seed_entry_reports_105(self):
        assert "XADM-PKG-105" in _codes(validate_package_manifest(_manifest(seeds=("",))))

    def test_unsafe_paths_safe_relative_accepted(self, tmp_path):
        (tmp_path / "seeds").mkdir()
        (tmp_path / "seeds" / "manifest.json").write_text(
            json.dumps({"version": 1, "app": "acme_crm", "config_keys": ["DEMO_KEY"]}), encoding="utf-8"
        )
        (tmp_path / "backend").mkdir()
        (tmp_path / "backend" / "settings.json").write_text(
            json.dumps({"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "default": ""}]}),
            encoding="utf-8",
        )
        manifest = _manifest(
            backend=BackendDeclaration(apps=("acme_crm",), settings_schema="backend/settings.json"),
            frontend=FrontendDeclaration(extensions="acme-crm/v2"),
            seeds=("seeds", "backend/seeds"),
            root=tmp_path,
        )
        assert validate_package_manifest(manifest) == []

    @pytest.mark.parametrize(
        "ref",
        [
            ContractRef(name="1bad", version="1"),
            ContractRef(name="acme.crm", version="v1"),
            ContractRef(name="acme.crm", version="1.x"),
        ],
    )
    def test_invalid_contracts_report_106(self, ref):
        for declaration in (
            ContractsDeclaration(provides=(ref,)),
            ContractsDeclaration(requires=(ref,)),
        ):
            assert "XADM-PKG-106" in _codes(validate_package_manifest(_manifest(contracts=declaration)))

    def test_invalid_enums_and_schema_version_report_102(self):
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(schema_version=1)))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(name="")))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(frontend=FrontendDeclaration(mode="cdn"))))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(data=DataDeclaration(retention="drop"))))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(data=DataDeclaration(purge="auto"))))
        assert "XADM-PKG-102" in _codes(
            validate_package_manifest(_manifest(backend=BackendDeclaration(assembly="bogus")))
        )
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(backend=BackendDeclaration(order=-1))))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(backend=BackendDeclaration(order=True))))

    def test_backend_app_configs_validation_reports_103(self):
        bad_format = BackendDeclaration(apps=("acme_crm",), app_configs=("acme_crm.config.AcmeConfig",))
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(backend=bad_format)))
        bad_label = BackendDeclaration(apps=("acme_crm",), app_configs=("Acme.apps.AcmeConfig",))
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(backend=bad_label)))
        length_mismatch = BackendDeclaration(
            apps=("acme_crm", "acme_extra"),
            app_configs=("acme_crm.apps.AcmeConfig",),
            assembly=ASSEMBLY_CORE,
        )
        assert "XADM-PKG-103" in _codes(validate_package_manifest(_manifest(backend=length_mismatch)))

    @pytest.mark.parametrize(
        "frontend",
        [
            ModuleFrontendDeclaration(views=("/abs/views/**",)),
            ModuleFrontendDeclaration(views=("views/../escape/**",)),
            ModuleFrontendDeclaration(api=("api/***",)),
            ModuleFrontendDeclaration(api=("api//dup.ts",)),
        ],
    )
    def test_unsafe_module_frontend_globs_report_105(self, frontend):
        manifest = _manifest(modules=(ModuleDeclaration(id="acme_crm", frontend=frontend),))
        assert "XADM-PKG-105" in _codes(validate_package_manifest(manifest))

    @pytest.mark.parametrize(
        ("frontend", "message"),
        [
            (ModuleFrontendDeclaration(i18n=("bad-ns",)), "不合法"),
            (ModuleFrontendDeclaration(i18n=("1ns",)), "不合法"),
            (ModuleFrontendDeclaration(i18n=("acmeCrm", "acmeCrm")), "重复声明"),
        ],
    )
    def test_invalid_module_frontend_i18n_reports_103(self, frontend, message):
        manifest = _manifest(modules=(ModuleDeclaration(id="acme_crm", frontend=frontend),))
        problems = validate_package_manifest(manifest)
        assert "XADM-PKG-103" in _codes(problems)
        assert any(message in problem.message for problem in problems)

    def test_valid_module_frontend_claims_accepted(self):
        frontend = ModuleFrontendDeclaration(
            views=("acme/**", "shared/acme.vue"),
            api=("acme.ts",),
            i18n=("acmeCrm", "acmeExtra"),
        )
        manifest = _manifest(modules=(ModuleDeclaration(id="acme_crm", frontend=frontend),))
        assert validate_package_manifest(manifest) == []

    def test_manual_assembly_allows_empty_or_unmatched_app_configs(self):
        manual_empty = BackendDeclaration(apps=("acme_crm",), assembly=ASSEMBLY_MANUAL)
        assert validate_package_manifest(_manifest(backend=manual_empty)) == []
        official = BackendDeclaration(
            apps=("acme_crm",),
            app_configs=("acme_crm.apps.AcmeConfig",),
            assembly=ASSEMBLY_CORE,
            order=10,
        )
        assert validate_package_manifest(_manifest(backend=official)) == []


class TestPermissionsAndSandboxDeclaration:
    def test_loads_permissions_and_full_sandbox_and_round_trips(self, tmp_path):
        sandbox = {
            "mode": "subprocess",
            "timeoutMs": 800,
            "maxConcurrency": 2,
            "circuitBreakerThreshold": 3,
            "resetMs": 1500,
            "memoryMb": 128,
            "cpuSeconds": 2,
        }
        payload = dict(FULL_MANIFEST)
        payload["permissions"] = ["event.publish", "event.*", "data.read"]
        payload["sandbox"] = sandbox
        manifest = load_package_manifest(_write_manifest(tmp_path / "ext", payload))

        assert manifest.permissions == ("event.publish", "event.*", "data.read")
        assert manifest.sandbox == SandboxDeclaration(
            mode="subprocess",
            timeout_ms=800,
            max_concurrency=2,
            circuit_breaker_threshold=3,
            reset_ms=1500,
            memory_mb=128,
            cpu_seconds=2,
        )
        assert manifest.sandbox.is_default is False
        assert manifest_to_dict(manifest) == payload

    def test_minimal_extensions_serialize_to_sparse_keys(self, tmp_path):
        payload = _minimal(
            permissions=["event.publish"],
            sandbox={"timeoutMs": 250, "memoryMb": 32},
        )
        manifest = load_package_manifest(_write_manifest(tmp_path / "min_ext", payload))
        data = manifest_to_dict(manifest)

        assert data["permissions"] == ["event.publish"]
        assert data["sandbox"] == {"timeoutMs": 250, "memoryMb": 32}
        reloaded = load_package_manifest(_write_manifest(tmp_path / "min_ext", data))
        assert reloaded == manifest

    def test_defaults_omit_extensions_and_reload_unchanged(self, tmp_path):
        directory = _write_manifest(tmp_path / "plain", _minimal())
        manifest = load_package_manifest(directory)

        assert manifest.permissions == ()
        assert manifest.sandbox == SandboxDeclaration()
        assert manifest.sandbox.is_default is True
        data = manifest_to_dict(manifest)
        assert "permissions" not in data
        assert "sandbox" not in data
        assert SandboxDeclaration().to_dict() == {}
        reloaded = load_package_manifest(_write_manifest(tmp_path / "plain", data))
        assert reloaded == manifest

    def test_sparse_and_partial_sandbox_round_trips(self, tmp_path):
        sparse = _minimal(sandbox={"mode": "subprocess"})
        manifest = load_package_manifest(_write_manifest(tmp_path / "sparse", sparse))
        assert manifest.sandbox == SandboxDeclaration(mode="subprocess")
        assert manifest.sandbox.to_dict() == {"mode": "subprocess"}
        data = manifest_to_dict(manifest)
        assert data["sandbox"] == {"mode": "subprocess"}
        assert load_package_manifest(_write_manifest(tmp_path / "sparse", data)) == manifest

        partial = _minimal(sandbox={"timeoutMs": 250, "memoryMb": 32})
        manifest = load_package_manifest(_write_manifest(tmp_path / "partial", partial))
        assert manifest.sandbox == SandboxDeclaration(timeout_ms=250, memory_mb=32)
        data = manifest_to_dict(manifest)
        assert data["sandbox"] == {"timeoutMs": 250, "memoryMb": 32}
        assert load_package_manifest(_write_manifest(tmp_path / "partial", data)) == manifest

    def test_boundary_sandbox_values_accepted(self, tmp_path):
        payload = _minimal(
            sandbox={
                "timeoutMs": 1,
                "maxConcurrency": 1,
                "circuitBreakerThreshold": 1,
                "resetMs": 1,
                "memoryMb": 0,
                "cpuSeconds": 0,
            }
        )
        manifest = load_package_manifest(_write_manifest(tmp_path / "boundary", payload))
        assert manifest.sandbox.timeout_ms == 1
        assert manifest.sandbox.is_default is False
        assert manifest_to_dict(manifest)["sandbox"] == {
            "timeoutMs": 1,
            "maxConcurrency": 1,
            "circuitBreakerThreshold": 1,
            "resetMs": 1,
        }

    @pytest.mark.parametrize(
        "permissions",
        ["event.publish", {"event.publish": True}, [1], [None], 7],
    )
    def test_wrong_permission_types_raise_102(self, tmp_path, permissions):
        directory = _write_manifest(tmp_path / "bad_perms", _minimal(permissions=permissions))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    @pytest.mark.parametrize(
        "permissions",
        [
            ["event"],
            ["Event.Publish"],
            ["event.*.x"],
            [""],
            ["event .publish"],
            ["event.publish", "event.publish"],
            ["data.read", " data.read "],
            ["*"],
            ["data.read", "*"],
            ["*", "*"],
        ],
    )
    def test_invalid_or_duplicate_permissions_raise_103(self, tmp_path, permissions):
        directory = _write_manifest(tmp_path / "bad_perms", _minimal(permissions=permissions))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-103"

    def test_top_level_wildcard_declaration_message_points_to_prefix_wildcard(self, tmp_path):
        directory = _write_manifest(tmp_path / "wildcard_perms", _minimal(permissions=["*"]))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-103"
        assert "顶层通配" in str(exc_info.value)
        assert "prefix.*" in str(exc_info.value)

    def test_prefix_wildcard_declaration_is_allowed(self, tmp_path):
        directory = _write_manifest(tmp_path / "prefix_perms", _minimal(permissions=["event.*", "event.publish"]))

        manifest = load_package_manifest(directory)

        assert manifest.permissions == ("event.*", "event.publish")

    def test_sandbox_upper_bounds_accepted(self, tmp_path):
        payload = _minimal(
            sandbox={
                "timeoutMs": 300_000,
                "maxConcurrency": 64,
                "circuitBreakerThreshold": 100,
                "resetMs": 3_600_000,
                "memoryMb": 4096,
                "cpuSeconds": 3600,
            }
        )
        manifest = load_package_manifest(_write_manifest(tmp_path / "max_sandbox", payload))
        assert manifest.sandbox.timeout_ms == 300_000
        assert manifest.sandbox.max_concurrency == 64
        assert manifest.sandbox.circuit_breaker_threshold == 100
        assert manifest.sandbox.reset_ms == 3_600_000
        assert manifest.sandbox.memory_mb == 4096
        assert manifest.sandbox.cpu_seconds == 3600
        assert validate_package_manifest(manifest) == []

    @pytest.mark.parametrize(
        "sandbox",
        [
            {"timeoutMs": 300_001},
            {"maxConcurrency": 65},
            {"circuitBreakerThreshold": 101},
            {"resetMs": 3_600_001},
            {"memoryMb": 4097},
            {"cpuSeconds": 3601},
        ],
    )
    def test_sandbox_over_upper_bound_raises_102(self, tmp_path, sandbox):
        directory = _write_manifest(tmp_path / "over_limit_sandbox", _minimal(sandbox=sandbox))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"
        assert "超过上限" in str(exc_info.value)

    @pytest.mark.parametrize(
        "sandbox",
        [
            [],
            "inprocess",
            {"mode": "thread"},
            {"mode": "Subprocess"},
            {"mode": 1},
            {"timeoutMs": 0},
            {"timeoutMs": -5},
            {"timeoutMs": "100"},
            {"timeoutMs": True},
            {"maxConcurrency": 0},
            {"circuitBreakerThreshold": 0},
            {"resetMs": 0},
            {"memoryMb": -1},
            {"memoryMb": "16"},
            {"memoryMb": False},
            {"cpuSeconds": -1},
            {"cpuSeconds": 1.5},
            {"unknownKey": 1},
        ],
    )
    def test_invalid_sandbox_raises_102(self, tmp_path, sandbox):
        directory = _write_manifest(tmp_path / "bad_sandbox", _minimal(sandbox=sandbox))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    def test_validate_reports_invalid_permissions(self):
        assert validate_package_manifest(_manifest(permissions=("event.*", "data.read"))) == []
        invalid = _manifest(permissions=("event.publish", "event"))
        assert "XADM-PKG-103" in _codes(validate_package_manifest(invalid))
        duplicate = _manifest(permissions=("event.publish", "event.publish"))
        assert "XADM-PKG-103" in _codes(validate_package_manifest(duplicate))
        wildcard = _manifest(permissions=("*",))
        wildcard_problems = validate_package_manifest(wildcard)
        assert "XADM-PKG-103" in _codes(wildcard_problems)
        assert any("顶层通配" in problem.message for problem in wildcard_problems)

    def test_validate_reports_invalid_sandbox(self):
        valid = _manifest(sandbox=SandboxDeclaration(mode="subprocess", timeout_ms=100))
        assert validate_package_manifest(valid) == []
        bad_mode = _manifest(sandbox=SandboxDeclaration(mode="thread"))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(bad_mode))
        for bad in (
            SandboxDeclaration(timeout_ms=0),
            SandboxDeclaration(max_concurrency=0),
            SandboxDeclaration(circuit_breaker_threshold=0),
            SandboxDeclaration(reset_ms=0),
            SandboxDeclaration(memory_mb=-1),
            SandboxDeclaration(cpu_seconds=-1),
        ):
            assert "XADM-PKG-102" in _codes(validate_package_manifest(_manifest(sandbox=bad))), bad
        for over in (
            SandboxDeclaration(timeout_ms=300_001),
            SandboxDeclaration(max_concurrency=65),
            SandboxDeclaration(circuit_breaker_threshold=101),
            SandboxDeclaration(reset_ms=3_600_001),
            SandboxDeclaration(memory_mb=4097),
            SandboxDeclaration(cpu_seconds=3601),
        ):
            problems = validate_package_manifest(_manifest(sandbox=over))
            assert "XADM-PKG-102" in _codes(problems), over
            assert any("超过上限" in problem.message for problem in problems), over
        assert "XADM-PKG-102" in _codes(
            validate_package_manifest(_manifest(sandbox=SandboxDeclaration(max_concurrency=True)))
        )

    def test_manifest_to_dict_without_extensions_keeps_existing_shape(self):
        data = manifest_to_dict(_manifest())
        assert set(data) == {
            "schemaVersion",
            "id",
            "name",
            "version",
            "kind",
            "description",
            "host",
            "sdk",
            "requires",
            "contracts",
            "modules",
            "backend",
            "frontend",
            "seeds",
            "data",
        }

    def test_sandbox_validation_messages_use_camel_case_field_names(self):
        problems = validate_package_manifest(_manifest(sandbox=SandboxDeclaration(timeout_ms=0)))
        assert "XADM-PKG-102" in _codes(problems)
        assert any("sandbox.timeoutMs" in problem.message for problem in problems)
        assert not any("sandbox.timeout_ms" in problem.message for problem in problems)


class TestPublisherMetadata:
    METADATA = {
        "authors": ["Alice", "Bob"],
        "license": "MIT",
        "homepage": "https://example.com/acme",
        "repository": "https://github.com/acme/crm",
        "tags": ["crm", "sales"],
        "icon": "assets/icon.png",
        "$schema": "https://xadmin.io/schema/xadmin-package.schema.json",
    }

    def test_loads_publisher_metadata_and_round_trips(self, tmp_path):
        directory = _write_manifest(tmp_path / "meta", _minimal(**self.METADATA))

        manifest = load_package_manifest(directory)

        assert manifest.authors == ("Alice", "Bob")
        assert manifest.license == "MIT"
        assert manifest.homepage == "https://example.com/acme"
        assert manifest.repository == "https://github.com/acme/crm"
        assert manifest.tags == ("crm", "sales")
        assert manifest.icon == "assets/icon.png"
        assert manifest.schema_ref == "https://xadmin.io/schema/xadmin-package.schema.json"
        assert validate_package_manifest(manifest) == []
        data = manifest_to_dict(manifest)
        assert data["authors"] == ["Alice", "Bob"]
        assert data["license"] == "MIT"
        assert data["homepage"] == "https://example.com/acme"
        assert data["repository"] == "https://github.com/acme/crm"
        assert data["tags"] == ["crm", "sales"]
        assert data["icon"] == "assets/icon.png"
        assert data["$schema"] == "https://xadmin.io/schema/xadmin-package.schema.json"
        assert load_package_manifest(_write_manifest(tmp_path / "meta", data)) == manifest

    def test_empty_publisher_metadata_is_omitted_from_serialization(self, tmp_path):
        manifest = load_package_manifest(_write_manifest(tmp_path / "plain_meta", _minimal()))

        data = manifest_to_dict(manifest)

        for key in (*self.METADATA, "$schema"):
            assert key not in data

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("authors", "Alice"),
            ("authors", [1]),
            ("license", 1),
            ("homepage", ["https://example.com"]),
            ("repository", True),
            ("tags", "crm"),
            ("tags", [1]),
            ("icon", 2),
            ("$schema", 3),
        ],
    )
    def test_wrong_publisher_metadata_types_raise_102(self, tmp_path, field, value):
        directory = _write_manifest(tmp_path / "bad_meta", _minimal(**{field: value}))

        with pytest.raises(PackageManifestError) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    def test_validate_reports_wrong_publisher_metadata_types_for_direct_manifest(self):
        manifest = _manifest(authors="Alice", tags=("crm", 1), license=1)  # type: ignore[arg-type]
        problems = validate_package_manifest(manifest)

        assert "XADM-PKG-102" in _codes(problems)
        assert any("authors" in problem.message for problem in problems)
        assert any("tags" in problem.message for problem in problems)
        assert any("license" in problem.message for problem in problems)


class TestRuntimeDeclaration:
    def test_loads_capabilities_in_declared_order_and_round_trips(self, tmp_path):
        payload = _minimal(runtime={"capabilities": ["menus", "routes", "storage"], "requiresRestart": True})
        manifest = load_package_manifest(_write_manifest(tmp_path / "runtime", payload))

        assert manifest.runtime == RuntimeDeclaration(
            capabilities=("menus", "routes", "storage"),
            requires_restart=True,
        )
        data = manifest_to_dict(manifest)
        assert data["runtime"] == {"capabilities": ["menus", "routes", "storage"], "requiresRestart": True}
        assert load_package_manifest(_write_manifest(tmp_path / "runtime", data)) == manifest

    def test_default_runtime_is_omitted_from_serialization(self, tmp_path):
        plain = load_package_manifest(_write_manifest(tmp_path / "plain", _minimal()))
        assert plain.runtime == RuntimeDeclaration()
        assert plain.runtime.is_default is True
        assert "runtime" not in manifest_to_dict(plain)

        sparse = load_package_manifest(
            _write_manifest(tmp_path / "sparse", _minimal(runtime={"capabilities": [], "requiresRestart": False}))
        )
        assert sparse.runtime == RuntimeDeclaration()
        assert "runtime" not in manifest_to_dict(sparse)

    def test_sparse_runtime_serialization_round_trips(self, tmp_path):
        for runtime in ({"requiresRestart": True}, {"capabilities": ["i18n", "hooks"]}):
            manifest = load_package_manifest(_write_manifest(tmp_path / "sparse_rt", _minimal(runtime=runtime)))
            data = manifest_to_dict(manifest)
            assert data["runtime"] == runtime
            assert load_package_manifest(_write_manifest(tmp_path / "sparse_rt", data)) == manifest

    @pytest.mark.parametrize(
        ("runtime", "message"),
        [
            ([], "runtime 必须是 JSON 对象"),
            ("routes", "runtime 必须是 JSON 对象"),
            ({"unknown": 1}, "未知字段"),
            ({"requiresRestart": "yes"}, "requiresRestart 必须是布尔值"),
            ({"requiresRestart": 1}, "requiresRestart 必须是布尔值"),
            ({"capabilities": "routes"}, "runtime.capabilities 必须是字符串数组"),
            ({"capabilities": ["routes", 1]}, r"runtime\.capabilities\[1\] 必须是字符串"),
            ({"capabilities": ["bogus"]}, "仅支持"),
            ({"capabilities": ["routes", " routes "]}, "重复声明"),
            ({"capabilities": ["models"]}, "Django-app 形态"),
            ({"capabilities": ["migrations"]}, "Django-app 形态"),
        ],
    )
    def test_invalid_runtime_raises_102(self, tmp_path, runtime, message):
        directory = _write_manifest(tmp_path / "bad_runtime", _minimal(runtime=runtime))

        with pytest.raises(PackageManifestError, match=message) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    def test_validate_accepts_valid_runtime(self):
        manifest = _manifest(runtime=RuntimeDeclaration(capabilities=("routes", "frontend"), requires_restart=True))
        assert validate_package_manifest(manifest) == []

    def test_validate_reports_invalid_runtime(self):
        unknown = _manifest(runtime=RuntimeDeclaration(capabilities=("bogus",)))
        problems = validate_package_manifest(unknown)
        assert "XADM-PKG-102" in _codes(problems)
        assert any("仅支持" in problem.message for problem in problems)

        duplicate = _manifest(runtime=RuntimeDeclaration(capabilities=("routes", "routes")))
        assert any("重复声明" in problem.message for problem in validate_package_manifest(duplicate))

        for capability in ("models", "migrations"):
            unsupported = _manifest(runtime=RuntimeDeclaration(capabilities=(capability,)))
            problems = validate_package_manifest(unsupported)
            assert "XADM-PKG-102" in _codes(problems)
            assert any("Django-app 形态" in problem.message for problem in problems)

        bad_flag = _manifest(runtime=RuntimeDeclaration(requires_restart="yes"))  # type: ignore[arg-type]
        assert "XADM-PKG-102" in _codes(validate_package_manifest(bad_flag))

    def test_seeds_parse_and_round_trip(self, tmp_path):
        seeds = [
            {"collection": "items", "file": "seeds/items.json"},
            {
                "collection": "statuses",
                "file": "seeds/statuses.json",
                "keyField": "code",
                "overwrite": True,
            },
            {"collection": "items", "file": "seeds/more-items.json"},
        ]
        manifest = load_package_manifest(_write_manifest(tmp_path / "seeded", _minimal(runtime={"seeds": seeds})))

        assert [seed.collection for seed in manifest.runtime.seeds] == ["items", "statuses", "items"]
        first, second, third = manifest.runtime.seeds
        assert (first.key_field, first.overwrite) == ("key", False)
        assert (second.file, second.key_field, second.overwrite) == ("seeds/statuses.json", "code", True)
        assert third.file == "seeds/more-items.json"

        data = manifest_to_dict(manifest)
        assert data["runtime"] == {
            "seeds": [
                {"collection": "items", "file": "seeds/items.json"},
                {
                    "collection": "statuses",
                    "file": "seeds/statuses.json",
                    "keyField": "code",
                    "overwrite": True,
                },
                {"collection": "items", "file": "seeds/more-items.json"},
            ]
        }
        assert load_package_manifest(_write_manifest(tmp_path / "seeded", data)) == manifest

    @pytest.mark.parametrize(
        ("seeds", "message"),
        [
            ("seeds/items.json", "runtime.seeds 必须是数组"),
            ({}, "runtime.seeds 必须是数组"),
            (["seeds/items.json"], r"runtime\.seeds\[0\] 必须是 JSON 对象"),
            ([{"collection": "items", "file": "seeds/items.json", "extra": 1}], "未知字段"),
            ([{"file": "seeds/items.json"}], "collection 必须是非空字符串"),
            ([{"collection": "   ", "file": "seeds/items.json"}], "collection 必须是非空字符串"),
            ([{"collection": "c" * 129, "file": "seeds/items.json"}], "长度不能超过 128"),
            ([{"collection": "items"}], "必须是安全的相对路径"),
            ([{"collection": "items", "file": "/etc/passwd"}], "必须是安全的相对路径"),
            ([{"collection": "items", "file": "../secrets.json"}], "必须是安全的相对路径"),
            ([{"collection": "items", "file": "seeds\\items.json"}], "必须是安全的相对路径"),
            ([{"collection": "items", "file": "seeds/items\x00.json"}], "必须是安全的相对路径"),
            ([{"collection": "items", "file": "C:/items.json"}], "必须是安全的相对路径"),
            ([{"collection": "items", "file": "seeds/items.json", "keyField": ""}], "keyField 必须是非空字符串"),
            ([{"collection": "items", "file": "seeds/items.json", "keyField": 1}], "keyField 必须是非空字符串"),
            ([{"collection": "items", "file": "seeds/items.json", "overwrite": "yes"}], "overwrite 必须是布尔值"),
        ],
    )
    def test_invalid_seeds_raise_102(self, tmp_path, seeds, message):
        directory = _write_manifest(tmp_path / "bad_seeds", _minimal(runtime={"seeds": seeds}))

        with pytest.raises(PackageManifestError, match=message) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    def test_validate_reports_invalid_seeds(self):
        manifest = _manifest(
            runtime=RuntimeDeclaration(seeds=(RuntimeSeedDeclaration(collection="items", file="seeds/items.json"),))
        )
        assert validate_package_manifest(manifest) == []

        bad_collection = _manifest(
            runtime=RuntimeDeclaration(seeds=(RuntimeSeedDeclaration(collection="", file="seeds/a.json"),))
        )
        assert "XADM-PKG-102" in _codes(validate_package_manifest(bad_collection))

        bad_file = _manifest(
            runtime=RuntimeDeclaration(seeds=(RuntimeSeedDeclaration(collection="items", file="../a.json"),))
        )
        problems = validate_package_manifest(bad_file)
        assert "XADM-PKG-102" in _codes(problems)
        assert any("安全" in problem.message for problem in problems)

        bad_entry = _manifest(runtime=RuntimeDeclaration(seeds=("not-a-seed",)))  # type: ignore[arg-type]
        assert "XADM-PKG-102" in _codes(validate_package_manifest(bad_entry))

    def test_public_routes_parse_and_round_trip(self, tmp_path):
        pattern = r"^/api/xadmin-ext/acme-crm/public/hello$"
        manifest = load_package_manifest(
            _write_manifest(tmp_path / "public", _minimal(runtime={"publicRoutes": [pattern]}))
        )
        assert manifest.runtime.public_routes == (pattern,)
        assert manifest.runtime.is_default is False
        data = manifest_to_dict(manifest)
        assert data["runtime"] == {"publicRoutes": [pattern]}
        assert load_package_manifest(_write_manifest(tmp_path / "public", data)) == manifest

    @pytest.mark.parametrize(
        ("public_routes", "message"),
        [
            ("/api/xadmin-ext/acme-crm/public$", "runtime.publicRoutes 必须是字符串数组"),
            ({}, "runtime.publicRoutes 必须是字符串数组"),
            ([""], r"runtime\.publicRoutes\[0\] 必须是非空字符串"),
            ([123], r"runtime\.publicRoutes\[0\] 必须是非空字符串"),
            (["/api/xadmin-ext/acme-crm/public$"], "宿主保留前缀"),
            ([r"^/api/xadmin-ext/other/public$"], "宿主保留前缀"),
            ([r"^/api/xadmin-ext/acme-crm/public$|^/api/identity/user$"], "宿主保留前缀"),
            ([r"^/api/xadmin-ext/acme-crm/(?#()x|.*"], "宿主保留前缀"),
            ([r"^/api/xadmin-ext/acme-crm/[](|.*]|.*"], "宿主保留前缀"),
        ],
    )
    def test_invalid_public_routes_raise_102(self, tmp_path, public_routes, message):
        directory = _write_manifest(tmp_path / "bad_public", _minimal(runtime={"publicRoutes": public_routes}))

        with pytest.raises(PackageManifestError, match=message) as exc_info:
            load_package_manifest(directory)

        assert exc_info.value.code == "XADM-PKG-102"

    def test_validate_reports_invalid_public_routes(self):
        pattern = r"^/api/xadmin-ext/acme-crm/public$"
        valid = _manifest(runtime=RuntimeDeclaration(public_routes=(pattern,)))
        assert validate_package_manifest(valid) == []

        invalid = _manifest(runtime=RuntimeDeclaration(public_routes=("/api/xadmin-ext/acme-crm/public$",)))
        problems = validate_package_manifest(invalid)
        assert "XADM-PKG-102" in _codes(problems)
        assert any("publicRoutes" in problem.message for problem in problems)

        bypass = _manifest(runtime=RuntimeDeclaration(public_routes=(r"^/api/xadmin-ext/acme-crm/(?#()x|.*",)))
        assert "XADM-PKG-102" in _codes(validate_package_manifest(bypass))

        bad_type = _manifest(runtime=RuntimeDeclaration(public_routes=("x",)))  # type: ignore[arg-type]
        assert "XADM-PKG-102" in _codes(validate_package_manifest(bad_type))


def test_frontend_package_is_optional_and_validated_when_present(tmp_path):
    minimal = _write_manifest(tmp_path / "acme-opt", _minimal())
    loaded = load_package_manifest(minimal)
    assert loaded.frontend.package == ""
    assert validate_package_manifest(loaded) == []

    bad = _write_manifest(tmp_path / "acme-bad", _minimal(frontend={"package": "@Bad/Name"}))
    manifest = load_package_manifest(bad)
    problems = validate_package_manifest(manifest)
    assert "XADM-PKG-102" in _codes(problems)
    assert any("frontend.package" in problem.message for problem in problems)


def test_module_label_key_and_impact_tables_optional_roundtrip(tmp_path):
    payload = _minimal(
        modules=[
            {
                "id": "acme_crm",
                "name": "CRM",
                "labelKey": "modules.acmeCrm.title",
                "impactTables": ["chat", "ai"],
            }
        ]
    )
    loaded = load_package_manifest(_write_manifest(tmp_path / "acme-mod", payload))
    module = loaded.modules[0]
    assert (module.label_key, module.impact_tables) == ("modules.acmeCrm.title", ("chat", "ai"))
    assert validate_package_manifest(loaded) == []
    data = manifest_to_dict(loaded)
    assert data["modules"][0]["labelKey"] == "modules.acmeCrm.title"
    assert data["modules"][0]["impactTables"] == ["chat", "ai"]

    bad = _minimal(modules=[{"id": "acme_crm", "impactTables": ["Bad-Table"]}])
    problems = validate_package_manifest(load_package_manifest(_write_manifest(tmp_path / "acme-bad", bad)))
    assert "XADM-PKG-104" in _codes(problems)


def test_module_spec_resolves_label_key_default():
    from common.core.modules.specs import ModuleSpec

    assert ModuleSpec(id="demo", label="示例").resolved_label_key == "modules.demo.label"
    assert ModuleSpec(id="demo", label="示例", label_key="custom.key").resolved_label_key == "custom.key"
