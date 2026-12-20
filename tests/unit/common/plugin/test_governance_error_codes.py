# -*- coding: utf-8 -*-
"""错误码与消息语言口径守护（PM-35）：扩展点 / 路由 / 能力 / 契约错误码稳定且中文主口径."""

from __future__ import annotations

import pytest

import common.contracts as core_contracts
from common.core.capability import register_capability, reset_capabilities, unregister_capability
from common.core.package import PackageManifest
from common.core.plugin.context import create_plugin_context
from common.core.plugin.extension_points import ExtensionPointError, ExtensionPointRegistry
from common.core.plugin.route_prefix import RuntimeRouteError, RuntimeRouteTypeError
from common.core.plugin.routes import RuntimeRouteRegistry
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT


@pytest.fixture(autouse=True)
def _cleanup():
    reset_capabilities()
    yield
    reset_capabilities()


def _manifest(package_id="acme_err", *, permissions=()):
    return PackageManifest(
        id=package_id,
        name=package_id,
        version="1.0.0",
        permissions=tuple(permissions),
    )


class TestExtensionPointGovernanceCodes:
    def test_host_point_protected_code_and_bilingual_message(self):
        context = create_plugin_context(_manifest(permissions=("extension.register",)))
        with pytest.raises(ExtensionPointError) as exc_info:
            context.define_extension_point(LIFECYCLE_HOOK_POINT)
        error = exc_info.value
        assert error.code == "XADM-PKG-411"
        assert error.reason == "host_point_protected"
        message = str(error)
        assert "宿主保留" in message and "XADM-PKG-411" in message
        context.cleanup()

    def test_reserved_metadata_code_and_bilingual_message(self):
        context = create_plugin_context(_manifest(permissions=("extension.register",)))
        with pytest.raises(ExtensionPointError) as exc_info:
            context.define_extension_point("acme.err.point", metadata={"execution": {"executor": "inline"}})
        error = exc_info.value
        assert error.code == "XADM-PKG-412"
        assert error.reason == "reserved_metadata"
        message = str(error)
        assert "宿主保留" in message and "reserved_metadata" in message
        context.cleanup()

    def test_unknown_point_code_and_bilingual_message(self):
        registry = ExtensionPointRegistry()
        with pytest.raises(ExtensionPointError) as exc_info:
            registry.resolve_point_id("unit.missing.point")
        error = exc_info.value
        assert error.code == "XADM-PKG-413"
        assert error.reason == "unknown_point"
        message = str(error)
        assert "未定义" in message and "not defined" in message

    def test_alias_cycle_code_and_bilingual_message(self):
        registry = ExtensionPointRegistry()
        registry._aliases.update({"unit.demo.a": "unit.demo.b", "unit.demo.b": "unit.demo.a"})  # noqa: SLF001 构造环
        with pytest.raises(ExtensionPointError) as exc_info:
            registry.resolve_point_id("unit.demo.a")
        error = exc_info.value
        assert error.code == "XADM-PKG-414"
        assert error.reason == "alias_cycle"
        message = str(error)
        assert "环" in message and "alias cycle" in message


class TestRouteErrorCodes:
    def test_invalid_pattern_code_415(self):
        registry = RuntimeRouteRegistry()
        with pytest.raises(RuntimeRouteError) as exc_info:
            registry.register("(", lambda request: None)
        assert type(exc_info.value) is RuntimeRouteError
        assert exc_info.value.code == "XADM-PKG-415"
        assert "非法" in str(exc_info.value) and "pattern" in str(exc_info.value)

    def test_invalid_route_arg_is_same_family_with_code_416(self):
        registry = RuntimeRouteRegistry()
        with pytest.raises(TypeError) as exc_info:
            registry.register(r"^/api/acme/x$", "not-callable")
        error = exc_info.value
        assert isinstance(error, RuntimeRouteError)
        assert isinstance(error, RuntimeRouteTypeError)
        assert error.code == "XADM-PKG-416"
        assert "可调用" in str(error) and "callable" in str(error)

    def test_invalid_methods_and_metadata_are_type_errors_with_code_416(self):
        registry = RuntimeRouteRegistry()
        with pytest.raises(RuntimeRouteError) as methods_info:
            registry.register(r"^/api/acme/x$", lambda request: None, methods=("BREW",))
        assert methods_info.value.code == "XADM-PKG-416"
        with pytest.raises(RuntimeRouteError) as metadata_info:
            registry.register(r"^/api/acme/x$", lambda request: None, metadata="bad")
        assert metadata_info.value.code == "XADM-PKG-416"


class TestCapabilityAndContractMessages:
    def test_capability_duplicate_message_is_bilingual(self):
        name = "unit.err.cap"
        register_capability(name, object())
        try:
            with pytest.raises(ValueError, match="already registered") as exc_info:
                register_capability(name, object())
        finally:
            unregister_capability(name)
        message = str(exc_info.value)
        assert "已注册" in message and "already registered" in message

    def test_capability_invalid_name_message_is_chinese_with_english_keyword(self):
        with pytest.raises(ValueError, match="invalid") as exc_info:
            register_capability("BadName", object())
        message = str(exc_info.value)
        assert "不合法" in message and "invalid" in message

    def test_contract_whitelist_error_message_is_bilingual(self):
        with pytest.raises(ValueError, match="is not declared") as exc_info:
            core_contracts.register_contract("acme.not_declared", object())
        message = str(exc_info.value)
        assert "白名单" in message and "is not declared" in message
        assert "acme.not_declared" in message
