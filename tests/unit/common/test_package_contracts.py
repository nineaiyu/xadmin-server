# -*- coding: utf-8 -*-
"""契约运行时解析守护：核心/包提供方、需求解析、版本协商与 SDK 同源导出。"""

import common.contracts as core_contracts
import common.core.package.contracts as contracts_module
import common.plugin_sdk as plugin_sdk
from common.core.package import (
    ContractEntry,
    ContractProvider,
    ContractRef,
    ContractRequirement,
    ContractResolution,
    ContractsDeclaration,
    PackageManifest,
    PackageRecord,
    Problem,
    resolve_contracts,
    validate_package_registry,
)

MISSING_MESSAGE = "contract {name}@{version} 未在核心契约或其他包 provides 中解析"


def _manifest(package_id, provides=(), requires=(), version="0.1.0"):
    return PackageManifest(
        id=package_id,
        name=package_id,
        version=version,
        contracts=ContractsDeclaration(
            provides=tuple(ContractRef(name, ver) for name, ver in provides),
            requires=tuple(ContractRef(name, ver) for name, ver in requires),
        ),
    )


def _record(manifest, manifest_path=""):
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=manifest.id,
        manifest_path=manifest_path,
    )


def _entry(resolution, name):
    return next(item for item in resolution.entries if item.name == name)


class TestResolveContracts:
    def test_core_contract_always_provided_and_resolved(self):
        assert "Menu" in core_contracts.__all__
        records = [_record(_manifest("app", requires=(("Menu", "1"),)))]

        resolution = resolve_contracts(records)

        assert resolution.problems == ()
        entry = _entry(resolution, "Menu")
        assert entry.source == "core"
        assert entry.providers == (ContractProvider(package="", name="Menu", version="1", source="core"),)
        assert entry.requirements == (
            ContractRequirement(package="app", name="Menu", version="1", resolved=True, selected_package=""),
        )
        assert entry.selected == ContractProvider(package="", name="Menu", version="1", source="core")
        assert entry.resolved is True

    def test_only_involved_contracts_and_entries_sorted_by_name(self):
        records = [
            _record(
                _manifest(
                    "consumer",
                    requires=(("zeta.contract", "1"), ("Menu", "1")),
                )
            ),
            _record(_manifest("provider", provides=(("zeta.contract", "1"), ("alpha.contract", "1")))),
            _record(_manifest("other", provides=(("alpha.contract", "1.2"),))),
        ]

        resolution = resolve_contracts(records)

        names = [entry.name for entry in resolution.entries]
        assert names == ["Menu", "alpha.contract", "zeta.contract"]
        assert "UserInfo" in core_contracts.__all__
        assert "UserInfo" not in names

    def test_package_contract_resolves_same_major_and_records_selected_package(self):
        records = [
            _record(_manifest("provider", provides=(("acme.widget", "1.2"),))),
            _record(_manifest("consumer", requires=(("acme.widget", "1"),))),
        ]

        resolution = resolve_contracts(records)

        assert resolution.problems == ()
        entry = _entry(resolution, "acme.widget")
        assert entry.source == "package"
        assert entry.providers == (
            ContractProvider(package="provider", name="acme.widget", version="1.2", source="package"),
        )
        assert entry.requirements == (
            ContractRequirement(
                package="consumer",
                name="acme.widget",
                version="1",
                resolved=True,
                selected_package="provider",
            ),
        )
        assert entry.selected == entry.providers[0]
        assert entry.resolved is True

    def test_major_version_mismatch_reports_205(self):
        records = [
            _record(_manifest("provider", provides=(("acme.widget", "1"),)), manifest_path="/tmp/provider/xadmin.json"),
            _record(
                _manifest("consumer", requires=(("acme.widget", "2"),)),
                manifest_path="/tmp/consumer/xadmin.json",
            ),
        ]

        resolution = resolve_contracts(records)

        assert resolution.problems == (
            Problem(
                code="XADM-PKG-205",
                message=MISSING_MESSAGE.format(name="acme.widget", version="2"),
                package="consumer",
                path="/tmp/consumer/xadmin.json",
            ),
        )
        entry = _entry(resolution, "acme.widget")
        assert entry.requirements == (
            ContractRequirement(
                package="consumer",
                name="acme.widget",
                version="2",
                resolved=False,
                selected_package="",
            ),
        )
        assert entry.resolved is False

    def test_missing_provider_reports_205_and_null_selected(self):
        records = [
            _record(
                _manifest("consumer", requires=(("acme.missing", "1"),)),
                manifest_path="/tmp/consumer/xadmin.json",
            )
        ]

        resolution = resolve_contracts(records)

        assert [problem.code for problem in resolution.problems] == ["XADM-PKG-205"]
        assert resolution.problems[0].package == "consumer"
        assert resolution.problems[0].path == "/tmp/consumer/xadmin.json"
        assert resolution.problems[0].message == MISSING_MESSAGE.format(name="acme.missing", version="1")
        entry = _entry(resolution, "acme.missing")
        assert entry.providers == ()
        assert entry.selected is None
        assert entry.resolved is False

    def test_highest_version_same_major_selected(self):
        records = [
            _record(_manifest("pkg-a", provides=(("acme.widget", "1.0.0"),))),
            _record(_manifest("pkg-b", provides=(("acme.widget", "1.10.0"),))),
            _record(_manifest("pkg-c", provides=(("acme.widget", "1.2.0"),))),
            _record(_manifest("consumer", requires=(("acme.widget", "1"),))),
        ]

        resolution = resolve_contracts(records)

        entry = _entry(resolution, "acme.widget")
        assert [item.package for item in entry.providers] == ["pkg-b", "pkg-c", "pkg-a"]
        assert entry.selected.package == "pkg-b"
        assert entry.selected.version == "1.10.0"
        assert entry.requirements[0].selected_package == "pkg-b"
        warnings = [problem for problem in resolution.problems if problem.code == "XADM-PKG-210"]
        assert len(warnings) == 1
        assert warnings[0].severity == "warning"
        assert "acme.widget" in warnings[0].message
        assert "pkg-b" in warnings[0].message

    def test_version_tie_breaks_by_package_id_ascending(self):
        records = [
            _record(_manifest("zeta", provides=(("acme.widget", "1.2.0"),))),
            _record(_manifest("alpha", provides=(("acme.widget", "1.2.0"),))),
            _record(_manifest("consumer", requires=(("acme.widget", "1"),))),
        ]

        resolution = resolve_contracts(records)

        entry = _entry(resolution, "acme.widget")
        assert [item.package for item in entry.providers] == ["alpha", "zeta"]
        assert entry.selected.package == "alpha"
        assert entry.requirements[0].selected_package == "alpha"
        warnings = [problem for problem in resolution.problems if problem.code == "XADM-PKG-210"]
        assert len(warnings) == 1
        assert warnings[0].severity == "warning"
        assert "alpha" in warnings[0].message

    def test_different_majors_retained_and_matched_per_requirement(self):
        records = [
            _record(_manifest("one", provides=(("acme.widget", "1.2"),))),
            _record(_manifest("two", provides=(("acme.widget", "2.0"),))),
            _record(_manifest("r1", requires=(("acme.widget", "1"),))),
            _record(_manifest("r2", requires=(("acme.widget", "2"),))),
        ]

        resolution = resolve_contracts(records)

        assert resolution.problems == ()
        entry = _entry(resolution, "acme.widget")
        assert [item.package for item in entry.providers] == ["two", "one"]
        assert entry.selected.package == "two"
        assert [item.selected_package for item in entry.requirements] == ["one", "two"]
        assert all(item.resolved for item in entry.requirements)

    def test_requirements_sorted_by_package_and_version(self):
        records = [
            _record(_manifest("zeta", requires=(("Menu", "2"),))),
            _record(_manifest("alpha", requires=(("Menu", "2"), ("Menu", "1")))),
        ]

        resolution = resolve_contracts(records)

        entry = _entry(resolution, "Menu")
        assert [(item.package, item.version) for item in entry.requirements] == [
            ("alpha", "1"),
            ("alpha", "2"),
            ("zeta", "2"),
        ]
        assert entry.resolved is True

    def test_core_provider_sorted_before_package_providers(self):
        records = [
            _record(_manifest("provider", provides=(("Menu", "9"),))),
            _record(_manifest("consumer", requires=(("Menu", "1"),))),
        ]

        resolution = resolve_contracts(records)

        entry = _entry(resolution, "Menu")
        assert [(item.source, item.package) for item in entry.providers] == [("core", ""), ("package", "provider")]
        assert entry.selected.source == "core"
        assert entry.requirements[0].resolved is True
        assert entry.requirements[0].selected_package == ""
        errors = [problem for problem in resolution.problems if problem.code == "XADM-PKG-211"]
        assert len(errors) == 1
        assert errors[0].severity == "error"
        assert errors[0].package == "provider"
        assert "Menu" in errors[0].message

    def test_providers_without_requirements_entry_resolved_true(self):
        records = [_record(_manifest("provider", provides=(("acme.widget", "1.0"),)))]

        resolution = resolve_contracts(records)

        entry = _entry(resolution, "acme.widget")
        assert entry.requirements == ()
        assert entry.resolved is True
        assert entry.selected.package == "provider"

    def test_official_package_may_provide_core_contract_without_211(self):
        official = PackageManifest(
            id="system",
            name="system",
            version="1.0.0",
            kind="official",
            contracts=ContractsDeclaration(provides=(ContractRef("Menu", "1"),)),
        )

        resolution = resolve_contracts([_record(official)])

        assert [problem.code for problem in resolution.problems] == []

    def test_empty_records_produce_empty_resolution(self):
        resolution = resolve_contracts([])

        assert resolution == ContractResolution(entries=(), problems=())
        assert resolution.entries == ()
        assert resolution.problems == ()

    def test_validate_package_registry_reuses_resolution_problems(self):
        records = [
            _record(_manifest("provider", provides=(("acme.widget", "1"),))),
            _record(
                _manifest(
                    "consumer",
                    requires=(("acme.widget", "2"), ("acme.missing", "1")),
                ),
                manifest_path="/tmp/consumer/xadmin.json",
            ),
        ]

        resolution = resolve_contracts(records)
        registry_problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        contract_problems = [problem for problem in registry_problems if problem.code == "XADM-PKG-205"]
        assert contract_problems == list(resolution.problems)
        assert [problem.message for problem in contract_problems] == [
            MISSING_MESSAGE.format(name="acme.widget", version="2"),
            MISSING_MESSAGE.format(name="acme.missing", version="1"),
        ]

    def test_validate_package_registry_passes_contract_warning_and_core_conflict_error(self):
        records = [
            _record(_manifest("pkg-a", provides=(("acme.widget", "1.0"),))),
            _record(_manifest("pkg-b", provides=(("acme.widget", "1.1"), ("Menu", "1")))),
        ]

        problems = validate_package_registry(records, host_version="5.1.1", sdk_backend_version="1")

        warning = next(problem for problem in problems if problem.code == "XADM-PKG-210")
        assert warning.severity == "warning"
        error = next(problem for problem in problems if problem.code == "XADM-PKG-211")
        assert error.severity == "error"
        assert error.package == "pkg-b"


class TestContractSdkSameSource:
    def test_plugin_sdk_reexports_same_objects(self):
        names = (
            "ContractEntry",
            "ContractProvider",
            "ContractRequirement",
            "ContractResolution",
            "resolve_contracts",
        )
        for name in names:
            assert name in plugin_sdk.__all__, name
            assert getattr(plugin_sdk, name) is getattr(contracts_module, name), name

    def test_package_init_reexports_same_objects(self):
        import common.core.package as package_init

        for name in ("ContractEntry", "ContractProvider", "ContractRequirement", "ContractResolution"):
            assert getattr(package_init, name) is getattr(contracts_module, name), name
            assert getattr(contracts_module, name).__module__ == "common.core.package.contracts"
        assert package_init.resolve_contracts is contracts_module.resolve_contracts
        assert plugin_sdk.ContractEntry is ContractEntry
        assert plugin_sdk.ContractProvider is ContractProvider
        assert plugin_sdk.ContractRequirement is ContractRequirement
