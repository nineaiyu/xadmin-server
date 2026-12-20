# -*- coding: utf-8 -*-
"""包级 ``requires`` / 插件契约运行时对「被 PACKAGE_DISABLE 摘除」的口径守护。

被摘除的官方包不进 ``INSTALLED_APPS``，但清单仍在盘上——注册表发现与依赖求解若只看
「清单存在」，第三方包对它的 ``requires`` / ``contracts.requires`` 会被静默满足。本组用例
锁定三处口径：

- registry 级校验（``validation._check_package_requires``）与运行期求解
  （``plugin.dependencies``）同码同口径：``requires`` 指向被摘包即依赖未满足；
- 插件运行期契约：核心契约的提供方包被摘除后只剩空实现，插件启用期复核与
  ``require_contract`` 一律 fail-closed 抛 ``ContractRuntimeError``，不让插件拿到空实现。
"""

import pytest

from common.core.package import (
    ContractRef,
    ContractsDeclaration,
    PackageManifest,
    PackageRecord,
    validate_package_registry,
)
from common.core.package.issue_codes import CODE_CONTRACT_UNRESOLVED, CODE_DEPENDENCY
from common.core.plugin.context import create_plugin_context
from common.core.plugin.contracts_runtime import (
    ContractRuntimeError,
    ensure_manifest_requires_available,
    reset_contract_registry,
)
from common.core.plugin.dependencies import resolve_plugin_order


def _manifest(package_id, *, requires=(), contract_requires=()):
    return PackageManifest(
        id=package_id,
        name=package_id,
        version="1.0.0",
        requires=tuple(requires),
        contracts=ContractsDeclaration(
            requires=tuple(ContractRef(name=name, version="1") for name in contract_requires),
        ),
    )


def _record(manifest):
    return PackageRecord(manifest=manifest, source="xadmin.json", entry=manifest.id, manifest_path="", registered=True)


@pytest.fixture(autouse=True)
def _clean_contract_state():
    reset_contract_registry()
    yield
    reset_contract_registry()


class TestRequiresDisabledPackage:
    def test_registry_reports_disabled_requires_target(self, settings):
        settings.PACKAGE_DISABLE = ["approval"]
        records = [
            _record(_manifest("acme", requires=("approval",))),
            _record(_manifest("approval")),
        ]

        problems = validate_package_registry(records)

        matched = [p for p in problems if p.code == CODE_DEPENDENCY and p.package == "acme"]
        assert len(matched) == 1
        assert "approval" in matched[0].message and "PACKAGE_DISABLE" in matched[0].message

    def test_runtime_solver_reports_disabled_requires_target(self, settings):
        settings.PACKAGE_DISABLE = ["approval"]
        manifests = [_manifest("acme", requires=("approval",)), _manifest("approval")]

        resolution = resolve_plugin_order(manifests)

        matched = [p for p in resolution.problems if p.code == CODE_DEPENDENCY and p.package == "acme"]
        assert len(matched) == 1
        assert "approval" in matched[0].message and "PACKAGE_DISABLE" in matched[0].message
        assert "approval" in resolution.missing
        assert resolution.ok is False

    def test_both_solvers_agree_on_code(self, settings):
        settings.PACKAGE_DISABLE = ["approval"]
        manifests = [_manifest("acme", requires=("approval",)), _manifest("approval")]
        records = [_record(manifest) for manifest in manifests]

        registry_codes = {p.code for p in validate_package_registry(records) if p.package == "acme"}
        runtime_codes = {p.code for p in resolve_plugin_order(manifests).problems if p.package == "acme"}

        assert registry_codes == runtime_codes == {CODE_DEPENDENCY}

    def test_enabled_target_satisfies_requires(self, settings):
        settings.PACKAGE_DISABLE = []
        manifests = [_manifest("acme", requires=("approval",)), _manifest("approval")]

        resolution = resolve_plugin_order(manifests)

        assert resolution.problems == ()
        assert resolution.order == ("approval", "acme")


class TestPluginRuntimeCoreContracts:
    def test_enable_check_rejects_core_contract_of_disabled_package(self, settings):
        settings.PACKAGE_DISABLE = ["open_platform"]
        manifest = _manifest("acme", contract_requires=("emit_webhook_event",))

        with pytest.raises(ContractRuntimeError) as excinfo:
            ensure_manifest_requires_available(manifest)

        assert excinfo.value.code == CODE_CONTRACT_UNRESOLVED
        assert "emit_webhook_event" in str(excinfo.value) and "open_platform" in str(excinfo.value)

    def test_require_contract_rejects_core_contract_of_disabled_package(self, settings):
        settings.PACKAGE_DISABLE = ["open_platform"]
        context = create_plugin_context(_manifest("acme", contract_requires=("emit_webhook_event",)))

        with pytest.raises(ContractRuntimeError) as excinfo:
            context.require_contract("emit_webhook_event")

        assert excinfo.value.code == CODE_CONTRACT_UNRESOLVED
        assert "open_platform" in str(excinfo.value)

    def test_enable_check_accepts_core_contract_when_provider_enabled(self, settings):
        settings.PACKAGE_DISABLE = []
        manifest = _manifest("acme", contract_requires=("emit_webhook_event",))

        ensure_manifest_requires_available(manifest)
