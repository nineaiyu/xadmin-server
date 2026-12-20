# -*- coding: utf-8 -*-
"""契约运行时解析守护：核心/包提供方、需求解析、版本协商与 SDK 同源导出。"""

from django.test import override_settings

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


class TestRemovedProviderPackage:
    """提供方包被摘除（``PACKAGE_DISABLE``）时：不参与提供，其核心契约只剩空实现、不满足依赖。"""

    REMOVED_MESSAGE = (
        "contract {name}@1 的提供方包 open_platform 已被 PACKAGE_DISABLE 摘除，"
        "核心契约仅余空实现（dependency unavailable）"
    )

    @staticmethod
    def _official(package_id, provides=(), requires=()):
        # 官方包的清单仍在盘上（注册表发现的「官方补全」会带上它）；只有官方包可声明提供核心契约
        return PackageManifest(
            id=package_id,
            name=package_id,
            version="1.0.0",
            kind="official",
            contracts=ContractsDeclaration(
                provides=tuple(ContractRef(name, ver) for name, ver in provides),
                requires=tuple(ContractRef(name, ver) for name, ver in requires),
            ),
        )

    @classmethod
    def _records(cls):
        return [
            _record(cls._official("open_platform", provides=(("emit_webhook_event", "1"),))),
            _record(
                _manifest("consumer", requires=(("emit_webhook_event", "1"),)),
                manifest_path="/tmp/consumer/xadmin.json",
            ),
        ]

    def test_removed_provider_leaves_core_contract_unresolved(self):
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            resolution = resolve_contracts(self._records())

        assert resolution.problems == (
            Problem(
                code="XADM-PKG-205",
                message=self.REMOVED_MESSAGE.format(name="emit_webhook_event"),
                package="consumer",
                path="/tmp/consumer/xadmin.json",
            ),
        )
        entry = _entry(resolution, "emit_webhook_event")
        assert entry.source == "core"
        assert [(item.source, item.package) for item in entry.providers] == [("core", "")]
        assert entry.requirements == (
            ContractRequirement(package="consumer", name="emit_webhook_event", version="1", resolved=False),
        )
        assert entry.resolved is False

    def test_without_removal_provider_package_counts_and_requirement_resolved(self):
        resolution = resolve_contracts(self._records())

        assert resolution.problems == ()
        entry = _entry(resolution, "emit_webhook_event")
        assert [(item.source, item.package) for item in entry.providers] == [("core", ""), ("package", "open_platform")]
        assert entry.requirements[0].resolved is True

    def test_removed_package_provides_nothing_even_if_listed(self):
        records = [_record(self._official("open_platform", provides=(("emit_webhook_event", "1"),)))]

        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            resolution = resolve_contracts(records)

        assert resolution == ContractResolution(entries=(), problems=())

    def test_removed_package_requirements_are_not_evaluated(self):
        records = [_record(self._official("ghost", requires=(("acme.missing", "1"),)))]

        with override_settings(PACKAGE_DISABLE=["ghost"]):
            resolution = resolve_contracts(records)

        assert resolution.problems == ()
        assert resolution.entries == ()

    def test_kernel_core_contracts_unaffected_by_removal(self):
        records = [_record(_manifest("consumer", requires=(("Menu", "1"),)))]

        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            resolution = resolve_contracts(records)

        assert resolution.problems == ()
        assert _entry(resolution, "Menu").requirements[0].resolved is True

    def test_injected_override_keeps_removed_provider_contract_satisfied(self):
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            core_contracts.register_contract("emit_webhook_event", object())
            try:
                resolution = resolve_contracts(self._records())
            finally:
                core_contracts.unregister_contract("emit_webhook_event")

        assert resolution.problems == ()
        assert _entry(resolution, "emit_webhook_event").requirements[0].resolved is True

    def test_validate_package_registry_reports_removed_provider(self):
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            problems = validate_package_registry(self._records(), host_version="5.1.1", sdk_backend_version="1")

        assert [problem.code for problem in problems] == ["XADM-PKG-205"]

    def test_unconfigured_django_settings_falls_back_to_static_resolution(self, monkeypatch):
        """独立运行的门禁脚本没有 Django settings：没有装配可言，按无摘除处理而不是报错。"""
        from django.core.exceptions import ImproperlyConfigured

        from common.core.package import availability

        def _unconfigured(*args: object) -> None:
            raise ImproperlyConfigured("settings are not configured")

        monkeypatch.setattr(availability, "disabled_package_ids", _unconfigured)
        monkeypatch.setattr(availability, "disabled_package_of_module", _unconfigured)
        with override_settings(PACKAGE_DISABLE=["open_platform"]):
            resolution = resolve_contracts(self._records())

        assert resolution.problems == ()
        assert _entry(resolution, "emit_webhook_event").requirements[0].resolved is True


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
