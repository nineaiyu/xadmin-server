# -*- coding: utf-8 -*-
"""运行期契约绑定守护：清单声明 → 启用期复核 → 运行期 provide_contract / require_contract."""

from __future__ import annotations

import pytest

import common.contracts as core_contracts
from common.core.events import reset_event_handlers
from common.core.package import ContractRef, ContractsDeclaration, PackageManifest
from common.core.plugin.container import reset_container
from common.core.plugin.context import create_plugin_context
from common.core.plugin.contracts_runtime import ContractRuntimeError, reset_contract_registry
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.lifecycle import PluginLoadError, PluginRuntimeManager, PluginState, reset_plugin_manager
from common.core.plugin.permissions import reset_permission_audit_hooks
from common.core.plugin.sandbox import reset_sandbox_manager
from tests.unit.common.plugin._runtime_plugin_fixtures import (
    records_for,
    reset_recorded,
    write_plugin,
)

A_SOURCE = """
def register(ctx):
    ctx.provide_contract("acme.widget", lambda: "impl-a")
"""

B_SOURCE = """
from tests.unit.common.plugin._runtime_plugin_fixtures import record_event


def register(ctx):
    impl = ctx.require_contract("acme.widget")
    record_event(ctx.package_id, "require", value=impl())
"""


@pytest.fixture(autouse=True)
def _clean_plugin_state():
    def _reset() -> None:
        reset_contract_registry()
        reset_recorded()
        reset_container()
        reset_extension_points()
        reset_event_handlers()
        reset_permission_audit_hooks()
        reset_sandbox_manager()
        reset_plugin_manager()

    _reset()
    yield
    _reset()


def _manifest(package_id, *, provides=(), requires=()):
    return PackageManifest(
        id=package_id,
        name=package_id,
        version="1.0.0",
        contracts=ContractsDeclaration(
            provides=tuple(ContractRef(name, version) for name, version in provides),
            requires=tuple(ContractRef(name, version) for name, version in requires),
        ),
    )


def _plugin(root, package_id, source, *, provides=(), requires=()):
    contracts = {}
    if provides:
        contracts["provides"] = [{"name": name, "version": version} for name, version in provides]
    if requires:
        contracts["requires"] = [{"name": name, "version": version} for name, version in requires]
    extra = {"contracts": contracts} if contracts else None
    return write_plugin(root / package_id, package_id, source, extra=extra)


class TestRuntimeContractBinding:
    def test_provider_consumer_binding_disable_and_reenable(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin(tmp_path, "acme_a", A_SOURCE, provides=(("acme.widget", "1"),)))
        manager.register(_plugin(tmp_path, "acme_b", B_SOURCE, requires=(("acme.widget", "1"),)))

        assert manager.enable("acme_a").state is PluginState.ENABLED
        assert manager.enable("acme_b").state is PluginState.ENABLED
        assert records_for("acme_b", "require")[-1]["value"] == "impl-a"

        manager.disable("acme_a")
        context_b = manager._records["acme_b"].context  # noqa: SLF001 校验禁用后运行期解析失效
        with pytest.raises(ContractRuntimeError) as exc_info:
            context_b.require_contract("acme.widget")
        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-205"
        assert "acme.widget" in message and "主版本 1" in message
        assert "无已启用提供方" in message and "no provider" in message

        assert manager.enable("acme_a").state is PluginState.ENABLED
        assert context_b.require_contract("acme.widget")() == "impl-a"

        manager.disable("acme_a")
        manager.disable("acme_b")

    def test_consumer_enable_rejected_when_provider_missing(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin(tmp_path, "acme_b", B_SOURCE, requires=(("acme.widget", "1"),)))

        with pytest.raises(PluginLoadError) as exc_info:
            manager.enable("acme_b")

        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-205"
        assert "acme.widget" in message and "主版本 1" in message
        assert "无已启用提供方" in message
        assert manager.get("acme_b").state is PluginState.FAILED

    def test_consumer_enable_rejected_on_provider_major_mismatch(self, tmp_path):
        manager = PluginRuntimeManager()
        manager.register(_plugin(tmp_path, "acme_a", A_SOURCE, provides=(("acme.widget", "2.0"),)))
        manager.register(_plugin(tmp_path, "acme_b", B_SOURCE, requires=(("acme.widget", "1"),)))

        manager.enable("acme_a")
        with pytest.raises(PluginLoadError) as exc_info:
            manager.enable("acme_b")

        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-205"
        assert "acme.widget" in message and "2.0" in message
        assert manager.get("acme_b").state is PluginState.FAILED
        manager.disable("acme_a")

    def test_core_contract_requires_passes_enable_and_resolves_layer1(self, tmp_path):
        sentinel = object()
        core_contracts.register_contract("Menu", sentinel)
        try:
            manager = PluginRuntimeManager()
            manager.register(
                _plugin(
                    tmp_path,
                    "acme_core_consumer",
                    "def register(ctx):\n    ctx.require_contract('Menu')\n",
                    requires=(("Menu", "1"),),
                )
            )
            assert manager.enable("acme_core_consumer").state is PluginState.ENABLED
            context = manager._records["acme_core_consumer"].context  # noqa: SLF001 校验宿主层 1 解析
            assert context.require_contract("Menu") is sentinel
            assert context.require_contract("Menu", 1) is sentinel
            with pytest.raises(ContractRuntimeError) as exc_info:
                context.require_contract("Menu", 2)
            assert exc_info.value.code == "XADM-PKG-205"
            assert "Menu" in str(exc_info.value)
            manager.disable("acme_core_consumer")
        finally:
            core_contracts.unregister_contract("Menu")


class TestProvideContractValidation:
    def test_provide_requires_manifest_declaration(self):
        context = create_plugin_context(_manifest("acme_a"))
        with pytest.raises(ContractRuntimeError) as exc_info:
            context.provide_contract("acme.widget", object())

        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-214"
        assert "acme.widget" in message and "未在清单" in message and "not declared" in message
        context.cleanup()

    def test_provide_core_contract_rejected(self):
        context = create_plugin_context(_manifest("acme_a", provides=(("Menu", "1"),)))
        with pytest.raises(ContractRuntimeError) as exc_info:
            context.provide_contract("Menu", object())

        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-211"
        assert "核心契约" in message and "core contract" in message
        context.cleanup()

    def test_duplicate_provider_rejected_and_cleanup_revokes(self):
        first = create_plugin_context(_manifest("acme_a", provides=(("acme.widget", "1"),)))
        second = create_plugin_context(_manifest("acme_b", provides=(("acme.widget", "1"),)))
        impl = lambda: "first"  # noqa: E731 保留对象身份供撤销校验
        assert first.provide_contract("acme.widget", impl) is impl
        with pytest.raises(ContractRuntimeError) as exc_info:
            second.provide_contract("acme.widget", lambda: "second")
        assert exc_info.value.code == "XADM-PKG-215"
        assert "acme.widget" in str(exc_info.value) and "重复" in str(exc_info.value)

        assert first.cleanup() == []
        assert second.provide_contract("acme.widget", lambda: "second")() == "second"
        assert second.cleanup() == []

    def test_require_major_argument_rejects_mismatch(self):
        provider = create_plugin_context(_manifest("acme_a", provides=(("acme.widget", "1.2"),)))
        consumer = create_plugin_context(_manifest("acme_b", requires=(("acme.widget", "1"),)))
        provider.provide_contract("acme.widget", lambda: "ok")
        assert consumer.require_contract("acme.widget")() == "ok"
        with pytest.raises(ContractRuntimeError) as exc_info:
            consumer.require_contract("acme.widget", 2)
        message = str(exc_info.value)
        assert exc_info.value.code == "XADM-PKG-205"
        assert "要求主版本 2" in message and "当前提供方 acme_a@1.2" in message
        provider.cleanup()
        consumer.cleanup()
