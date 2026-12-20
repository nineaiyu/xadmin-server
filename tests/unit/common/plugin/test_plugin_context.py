# -*- coding: utf-8 -*-
"""插件上下文（common.core.plugin.context）单元测试：权限、注册面、清理与沙箱执行。"""

import json
import time
from pathlib import Path

import pytest

from common.core.capability import (
    get_capability,
    get_capability_record,
    register_capability,
    reset_capabilities,
    unregister_capability,
)
from common.core.events import (
    DomainEvent,
    dispatch_event,
    emit_event,
    handler_identity,
    list_event_handlers,
    register_event_handler,
    reset_event_handlers,
    unregister_event_handler,
)
from common.core.package import PackageManifest, SandboxDeclaration, TrustResolver
from common.core.plugin.container import ServiceContainer, ServiceNotRegisteredError, reset_container
from common.core.plugin.context import PluginContext, create_plugin_context, sandbox_policy_from_manifest
from common.core.plugin.extension_points import (
    ExtensionPointError,
    ExtensionPointRegistry,
    get_extension_registry,
    reset_extension_points,
)
from common.core.plugin.permissions import (
    CAPABILITY_REGISTER,
    EVENT_PUBLISH,
    EVENT_SUBSCRIBE,
    EXTENSION_REGISTER,
    SANDBOX_SPAWN,
    SERVICE_REGISTER,
    PermissionPolicy,
    PluginPermissionError,
    PluginSecurityContext,
    current_security_context,
    register_permission_audit_hook,
    reset_permission_audit_hooks,
    security_scope,
)
from common.core.plugin.sandbox import SandboxPolicy, reset_sandbox_manager
from common.core.plugin.standard_points import AUTH_POLICY_POINT, LIFECYCLE_HOOK_POINT

TARGET_MODULE = "tests.unit.common.plugin._sandbox_targets"


@pytest.fixture(autouse=True)
def _clean_global_state():
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    yield
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()


def _manifest(
    package_id="acme_crm",
    *,
    permissions=(),
    sandbox=None,
    kind="third-party",
    root=None,
):
    return PackageManifest(
        id=package_id,
        name="Acme CRM",
        version="1.0.0",
        kind=kind,
        permissions=tuple(permissions),
        sandbox=sandbox or SandboxDeclaration(),
        root=root or Path(),
    )


ALL_PERMISSIONS = (
    SERVICE_REGISTER,
    EXTENSION_REGISTER,
    EVENT_SUBSCRIBE,
    EVENT_PUBLISH,
    CAPABILITY_REGISTER,
    SANDBOX_SPAWN,
)


class TestContextFactory:
    def test_factory_resolves_policy_and_sandbox_policy(self, tmp_path):
        declaration = SandboxDeclaration(
            mode="subprocess",
            timeout_ms=800,
            max_concurrency=2,
            circuit_breaker_threshold=3,
            reset_ms=1500,
            memory_mb=64,
            cpu_seconds=1,
        )
        manifest = _manifest(permissions=("event.publish",), sandbox=declaration, root=tmp_path)
        host = ServiceContainer()
        registry = ExtensionPointRegistry()
        policy = PermissionPolicy(trusted_permissions=("data.read",))
        context = create_plugin_context(
            manifest,
            host_container=host,
            policy=policy,
            registry=registry,
            metadata={"origin": "test"},
        )
        assert isinstance(context, PluginContext)
        assert context.package_id == "acme_crm"
        assert context.version == "1.0.0"
        assert context.manifest is manifest
        assert context.root == tmp_path
        assert context.host_container is host
        assert context.extensions is registry
        assert context.metadata == {"origin": "test"}
        assert context.security_context.permissions == frozenset({"event.publish", "data.read"})
        assert context.security_context.metadata["trusted_permissions"] == ["data.read"]
        assert context.sandbox_policy == SandboxPolicy(
            mode="subprocess",
            timeout_ms=800,
            max_concurrency=2,
            circuit_breaker_threshold=3,
            reset_ms=1500,
            memory_mb=64,
            cpu_seconds=1,
        )

    def test_sandbox_policy_from_manifest_variants(self):
        assert sandbox_policy_from_manifest(_manifest()) == SandboxPolicy()
        mapping_manifest = PackageManifest(
            id="demo",
            name="Demo",
            version="1.0.0",
            sandbox={"mode": "inprocess", "timeoutMs": 123},
        )
        assert sandbox_policy_from_manifest(mapping_manifest).timeout_ms == 123

    def test_official_manifest_gets_wildcard_permissions(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_ids={"acme_crm"}))
        context = create_plugin_context(_manifest(kind="official"), policy=policy)
        assert context.security_context.permissions == frozenset({"*"})
        context.provide_service("svc", lambda: "ok")
        assert context.resolve_service("svc") == "ok"
        context.cleanup()


class TestPermissionEnforcement:
    def test_registration_methods_require_declared_permissions(self):
        context = create_plugin_context(_manifest())
        calls = [
            lambda: context.provide_service("svc", lambda: 1),
            lambda: context.register_extension(LIFECYCLE_HOOK_POINT, "acme.bad", lambda payload: None),
            lambda: context.define_extension_point("acme.ctx.point"),
            lambda: context.on_event("acme.ctx.event", lambda event: None),
            lambda: context.provide_capability("acme.ctx.cap", lambda: 1),
            lambda: context.emit_event("acme.ctx.event", {"value": 1}),
            lambda: context.register_lifecycle_hook(lambda payload: None),
            lambda: context.execute_remote(f"{TARGET_MODULE}:echo", {"a": 1}),
        ]
        denied: list[str] = []
        register_permission_audit_hook(lambda ctx, permission: denied.append(permission))
        for call in calls:
            with pytest.raises(PluginPermissionError) as exc_info:
                call()
            assert exc_info.value.code == "XADM-PKG-410"
            assert exc_info.value.package_id == "acme_crm"
        assert denied == [
            SERVICE_REGISTER,
            EXTENSION_REGISTER,
            EXTENSION_REGISTER,
            EVENT_SUBSCRIBE,
            CAPABILITY_REGISTER,
            EVENT_PUBLISH,
            EXTENSION_REGISTER,
            SANDBOX_SPAWN,
        ]
        assert not context.container.has("svc")
        assert get_extension_registry().list_contributions(LIFECYCLE_HOOK_POINT) == []
        assert get_extension_registry().get("acme.ctx.point") is None
        assert list_event_handlers("acme.ctx.event") == ()
        assert get_capability("acme.ctx.cap") is None

    def test_nested_security_scope_is_restored_after_success_and_failure(self):
        outer = PluginSecurityContext(package_id="outer", permissions=frozenset({"data.read"}))
        denied = create_plugin_context(_manifest("acme_crm"))
        allowed = create_plugin_context(_manifest("acme_other", permissions=(SERVICE_REGISTER,)))
        with security_scope(outer):
            with pytest.raises(PluginPermissionError):
                denied.provide_service("svc", lambda: 1)
            assert current_security_context() is outer
            allowed.provide_service("svc", lambda: 2)
            assert current_security_context() is outer
        assert current_security_context() is None
        assert allowed.resolve_service("svc") == 2


class TestRegistrationAndCleanup:
    def test_full_registration_cleanup_and_stats(self):
        host = ServiceContainer()
        host.register("host.svc", lambda: "host", metadata={"plugin_accessible": True})
        host.register("shared", lambda: "host-shared")
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS), host_container=host)
        context.define_extension_point("acme.ctx.hook", category="test", description="ctx point", metadata={"k": 1})
        contribution = context.register_extension(
            "acme.ctx.hook",
            "acme.ctx.contrib",
            lambda value=None: value,
            priority=4,
            metadata={"m": 1},
        )
        assert contribution.package == "acme_crm"
        assert contribution.priority == 4
        assert context.extensions.get("acme.ctx.hook", "acme.ctx.contrib") is contribution

        context.provide_service("greeter", lambda: "hi")
        context.provide_service("shared", lambda: "local-shared")
        assert context.resolve_service("greeter") == "hi"
        assert context.resolve_service("shared") == "local-shared"
        assert context.resolve_service("host.svc") == "host"
        assert context.resolve_service("missing", "fallback") == "fallback"
        with pytest.raises(ServiceNotRegisteredError):
            context.resolve_service("missing")

        received = []
        context.on_event("acme.ctx.event", received.append, priority=2)
        delivered = context.emit_event("acme.ctx.event", {"value": 42})
        assert delivered == 1
        event = received[0]
        assert event.name == "acme.ctx.event"
        assert event.payload == {"value": 42}
        assert event.source == "acme_crm"
        assert event.version == "1"

        provider = lambda: "capability"  # noqa: E731
        assert context.provide_capability("acme.ctx.cap", provider) is provider
        record = get_capability_record("acme.ctx.cap")
        assert record is not None
        assert record.provider is provider
        assert record.package == "acme_crm"

        hook_payloads = []
        hook_id = context.register_lifecycle_hook(lambda payload: hook_payloads.append(payload), priority=1)
        second_id = context.register_lifecycle_hook(lambda payload: hook_payloads.append(payload))
        assert hook_id != second_id
        assert hook_id.startswith("acme_crm.lifecycle")
        context.extensions.call(
            LIFECYCLE_HOOK_POINT,
            {"hook": "enable", "package_id": "acme_crm", "version": "1.0.0", "state": "enabled"},
        )
        assert len(hook_payloads) == 2

        assert context.registered == {
            "services": 2,
            "extensions": 1,
            "extension_points": 1,
            "events": 1,
            "capabilities": 1,
            "lifecycle_hooks": 2,
            "routes": 0,
        }

        assert context.cleanup() == []
        assert not context.container.has("greeter")
        assert not context.container.has("shared")
        assert context.extensions.get("acme.ctx.hook") is None
        assert context.extensions.get("acme.ctx.hook", "acme.ctx.contrib") is None
        assert list_event_handlers("acme.ctx.event") == ()
        assert get_capability("acme.ctx.cap") is None
        assert get_capability_record("acme.ctx.cap") is None
        assert all(item.package != "acme_crm" for item in context.extensions.list_contributions(LIFECYCLE_HOOK_POINT))
        assert context.cleanup() == []

    def test_scoped_service_disposed_on_scope_exit(self):
        disposed = []
        context = create_plugin_context(_manifest(permissions=(SERVICE_REGISTER,)))
        context.provide_service("scoped", object, lifetime="scoped", dispose=disposed.append)
        with context.scope() as scope:
            first = scope.resolve("scoped")
            assert scope.resolve("scoped") is first
        assert disposed == [first]
        second = context.container.resolve("scoped")
        assert second is not first

    def test_service_dependencies_are_injected(self):
        context = create_plugin_context(_manifest(permissions=(SERVICE_REGISTER,)))
        context.provide_service("number", lambda: 2)
        context.provide_service("plus_one", lambda value: value + 1, dependencies=("number",))
        assert context.resolve_service("plus_one") == 3

    def test_with_statement_cleans_up(self):
        context = create_plugin_context(_manifest(permissions=(CAPABILITY_REGISTER,)))
        with context as entered:
            assert entered is context
            context.provide_capability("acme.ctx.ctxcap", lambda: 1)
            assert get_capability("acme.ctx.ctxcap") is not None
        assert get_capability("acme.ctx.ctxcap") is None

    def test_cleanup_is_idempotent_when_externally_unregistered(self):
        registry = get_extension_registry()
        registry.define("acme.ctx.custom", category="test")
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS))
        handler = lambda event: None  # noqa: E731
        context.provide_service("svc", lambda: 1)
        context.register_extension("acme.ctx.custom", "acme.ctx.cid", lambda: "x")
        context.on_event("acme.ctx.event", handler)
        context.provide_capability("acme.ctx.cap", lambda: 1)

        registry.unregister("acme.ctx.custom", "acme.ctx.cid")
        unregister_event_handler("acme.ctx.event", handler)
        unregister_capability("acme.ctx.cap")
        context.container.clear()

        assert context.cleanup() == []
        assert context.cleanup() == []
        assert registry.get("acme.ctx.custom", "acme.ctx.cid") is None
        assert registry.get("acme.ctx.custom") is not None
        registry.reset_point("acme.ctx.custom")

    def test_replaced_capability_is_restored_on_cleanup(self):
        base = lambda: "base"  # noqa: E731
        register_capability("acme.ctx.cap", base, version="2", package="host_pkg", metadata={"origin": "host"})
        context = create_plugin_context(_manifest(permissions=(CAPABILITY_REGISTER,)))
        replacement = lambda: "plugin"  # noqa: E731
        context.provide_capability("acme.ctx.cap", replacement, replace=True)
        assert get_capability("acme.ctx.cap") is replacement
        assert context.cleanup() == []
        restored = get_capability_record("acme.ctx.cap")
        assert restored is not None
        assert restored.provider is base
        assert restored.version == "2"
        assert restored.package == "host_pkg"
        assert restored.metadata == {"origin": "host"}
        context.cleanup()
        assert get_capability("acme.ctx.cap") is base

    def test_duplicate_capability_without_replace_keeps_existing(self):
        base = lambda: "base"  # noqa: E731
        register_capability("acme.ctx.cap", base)
        context = create_plugin_context(_manifest(permissions=(CAPABILITY_REGISTER,)))
        with pytest.raises(ValueError, match="already registered"):
            context.provide_capability("acme.ctx.cap", lambda: "other")
        assert get_capability("acme.ctx.cap") is base
        assert context.cleanup() == []
        assert get_capability("acme.ctx.cap") is base

    def test_defining_point_restores_previous_definition(self):
        registry = get_extension_registry()
        original = registry.define(
            "acme.ctx.sharedh",
            version="1",
            category="original",
            description="original desc",
            metadata={"origin": True},
            stability="stable",
        )
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)))
        context.define_extension_point(
            "acme.ctx.sharedh",
            version="1",
            category="overridden",
            description="new desc",
            metadata={"new": True},
            replace=True,
        )
        assert registry.get("acme.ctx.sharedh").category == "overridden"
        context.cleanup()
        restored = registry.get("acme.ctx.sharedh")
        assert restored == original
        assert restored.stability == "stable"

    def test_defined_point_cleanup_removes_point_and_leftover_contributions(self):
        registry = get_extension_registry()
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS))
        context.define_extension_point("acme.ctx.created", category="test")
        registry.register("acme.ctx.created", "external.contrib", lambda: "x")
        assert registry.get("acme.ctx.created") is not None
        assert registry.get("acme.ctx.created", "external.contrib") is not None

        assert context.cleanup() == []
        assert registry.get("acme.ctx.created") is None
        assert registry.get("acme.ctx.created", "external.contrib") is None
        assert registry.list_contributions("acme.ctx.created") == []
        assert context.cleanup() == []

    def test_defined_point_cleanup_cleans_aliases_and_adapters(self):
        registry = ExtensionPointRegistry()
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS), registry=registry)
        context.define_extension_point("acme.ctx.aliaspoint", version="2")
        registry.define_alias("acme.ctx.legacy", "acme.ctx.aliaspoint")
        registry.register_adapter("acme.ctx.aliaspoint", 1, lambda provider, *args, **kwargs: provider(*args, **kwargs))

        assert context.cleanup() == []
        assert registry.get("acme.ctx.aliaspoint") is None
        assert registry.get("acme.ctx.legacy") is None
        assert registry.list_aliases() == {}
        assert registry.list_points() == []

    def test_plugin_cannot_define_standard_point_even_on_custom_registry(self):
        registry = ExtensionPointRegistry()
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS), registry=registry)
        with pytest.raises(ExtensionPointError) as exc_info:
            context.define_extension_point(LIFECYCLE_HOOK_POINT, category="custom")
        assert exc_info.value.code == "XADM-PKG-411"
        assert registry.get(LIFECYCLE_HOOK_POINT) is None
        assert context.registered["extension_points"] == 0
        assert context.cleanup() == []
        assert registry.get(LIFECYCLE_HOOK_POINT) is None

    def test_plugin_cannot_replace_standard_point(self):
        registry = get_extension_registry()
        before = registry.get(AUTH_POLICY_POINT)
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)))
        with pytest.raises(ExtensionPointError) as exc_info:
            context.define_extension_point(AUTH_POLICY_POINT, category="hijack", metadata={"x": 1}, replace=True)
        assert exc_info.value.code == "XADM-PKG-411"
        assert registry.get(AUTH_POLICY_POINT) == before
        assert context.registered["extension_points"] == 0
        assert context.cleanup() == []

    def test_plugin_cannot_override_host_owned_point_or_reserved_metadata(self):
        registry = get_extension_registry()
        registry.define("acme.ctx.hostowned", metadata={"security": {"host_opt_in": True}})
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)))
        with pytest.raises(ExtensionPointError) as exc_info:
            context.define_extension_point("acme.ctx.hostowned", description="override", replace=True)
        assert exc_info.value.code == "XADM-PKG-411"
        assert registry.get("acme.ctx.hostowned").metadata == {"security": {"host_opt_in": True}}
        for reserved in ({"execution": {"executor": "hub"}}, {"security": {"host_opt_in": True}}, {"host_owned": True}):
            with pytest.raises(ExtensionPointError) as exc_info:
                context.define_extension_point("acme.ctx.reserved", metadata=reserved)
            assert exc_info.value.code == "XADM-PKG-412"
        assert registry.get("acme.ctx.reserved") is None
        assert context.cleanup() == []

    def test_plugin_cannot_replace_standard_point_through_alias(self):
        registry = get_extension_registry()
        registry.define_alias("acme.ctx.alias_auth", AUTH_POLICY_POINT)
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)))
        with pytest.raises(ExtensionPointError) as exc_info:
            context.define_extension_point("acme.ctx.alias_auth", description="override", replace=True)
        assert exc_info.value.code == "XADM-PKG-411"
        assert registry.get(AUTH_POLICY_POINT).description != "override"
        assert context.cleanup() == []
        registry.reset_point("acme.ctx.alias_auth")

    def test_custom_extension_point_still_works_for_plugin(self):
        registry = get_extension_registry()
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)))
        spec = context.define_extension_point("acme.ctx.allowed", category="custom", metadata={"k": "v"})
        assert spec.point_id == "acme.ctx.allowed"
        assert context.registered["extension_points"] == 1
        assert context.cleanup() == []
        assert registry.get("acme.ctx.allowed") is None

    def test_register_lifecycle_hook_on_custom_registry_defines_point(self):
        registry = ExtensionPointRegistry()
        context = create_plugin_context(_manifest(permissions=(EXTENSION_REGISTER,)), registry=registry)
        hook_id = context.register_lifecycle_hook(lambda payload: payload)
        assert registry.get(LIFECYCLE_HOOK_POINT) is not None
        assert registry.get(LIFECYCLE_HOOK_POINT, hook_id) is not None
        context.cleanup()
        assert registry.get(LIFECYCLE_HOOK_POINT, hook_id) is None


class TestHostServiceAccess:
    def test_host_service_requires_plugin_accessible_metadata(self):
        host = ServiceContainer()
        host.register("host.public", lambda: "public", metadata={"plugin_accessible": True})
        host.register("host.private", lambda: "private")
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS), host_container=host)
        assert host.is_plugin_accessible("host.public") is True
        assert host.is_plugin_accessible("host.private") is False
        assert host.is_plugin_accessible("host.missing") is False
        assert context.resolve_service("host.public") == "public"
        assert context.resolve_service("host.private", "fallback") == "fallback"
        with pytest.raises(ServiceNotRegisteredError):
            context.resolve_service("host.private")

    def test_local_service_still_resolves_without_host_marker(self):
        host = ServiceContainer()
        host.register("shared", lambda: "host", metadata={"plugin_accessible": True})
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS), host_container=host)
        context.provide_service("local.private", lambda: "local")
        assert context.resolve_service("local.private") == "local"
        assert context.resolve_service("shared") == "host"


class TestExtensionExecutionStateCleanup:
    def test_cleanup_discards_extension_execution_state(self, monkeypatch):
        calls = []

        def fake_discard(point_id, contribution_id):
            calls.append((point_id, contribution_id))

        monkeypatch.setattr("common.core.plugin.hub.discard_extension_execution_state", fake_discard, raising=False)
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS))
        context.define_extension_point("acme.ctx.exec")
        context.register_extension("acme.ctx.exec", "acme.ctx.cid", lambda: "x")
        assert context.cleanup() == []
        assert ("acme.ctx.exec", "acme.ctx.cid") in calls

    def test_cleanup_tolerates_missing_or_failing_execution_state_discard(self, monkeypatch):
        monkeypatch.delattr("common.core.plugin.hub.discard_extension_execution_state", raising=False)
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS))
        context.define_extension_point("acme.ctx.exec")
        context.register_extension("acme.ctx.exec", "acme.ctx.cid", lambda: "x")
        assert context.cleanup() == []
        assert context.extensions.get("acme.ctx.exec", "acme.ctx.cid") is None

        def broken_discard(point_id, contribution_id):
            raise RuntimeError("state boom")

        monkeypatch.setattr("common.core.plugin.hub.discard_extension_execution_state", broken_discard, raising=False)
        context = create_plugin_context(_manifest(permissions=ALL_PERMISSIONS))
        context.define_extension_point("acme.ctx.exec")
        context.register_extension("acme.ctx.exec", "acme.ctx.cid", lambda: "x")
        assert context.cleanup() == []
        assert context.extensions.get("acme.ctx.exec", "acme.ctx.cid") is None


class TestTranslate:
    def _write_locales(self, root: Path) -> None:
        locales = root / "locales"
        locales.mkdir(parents=True, exist_ok=True)
        (locales / "zh.json").write_text(json.dumps({"menu": {"title": "菜单"}}), encoding="utf-8")
        (locales / "en.json").write_text(json.dumps({"menu": {"title": "Menu"}}), encoding="utf-8")

    def test_translate_reads_locales_and_falls_back(self, tmp_path):
        self._write_locales(tmp_path)
        context = create_plugin_context(_manifest(root=tmp_path))
        assert context.translate("menu.title", language="zh") == "菜单"
        assert context.translate("menu.title", language="en") == "Menu"
        assert context.translate("missing.key", language="zh") == "missing.key"
        assert context.translate("missing.key", default="默认", language="zh") == "默认"

    def test_translate_without_root_or_locales_falls_back(self, tmp_path):
        context = create_plugin_context(_manifest())
        assert context.translate("menu.title") == "menu.title"
        assert context.translate("menu.title", default="默认") == "默认"
        empty = create_plugin_context(_manifest(root=tmp_path))
        assert empty.translate("menu.title", language="zh") == "menu.title"
        assert empty.translate("menu.title", default="默认", language="zh") == "默认"

    def test_translate_after_cleanup_still_safe(self, tmp_path):
        self._write_locales(tmp_path)
        context = create_plugin_context(_manifest(root=tmp_path))
        assert context.translate("menu.title", language="zh") == "菜单"
        assert context.cleanup() == []
        assert context.translate("menu.title", language="zh") == "菜单"


class TestSandboxExecution:
    def test_execute_success_context_and_exception(self):
        manifest = _manifest(
            permissions=("data.read",),
            sandbox=SandboxDeclaration(timeout_ms=300, max_concurrency=2, circuit_breaker_threshold=2, reset_ms=1000),
        )
        context = create_plugin_context(manifest)

        def guarded(value):
            from common.core.plugin.permissions import require_permission

            assert current_security_context() is context.security_context
            require_permission("data.read")
            return value * 2

        result = context.execute(guarded, 21, key="ok")
        assert result.ok is True
        assert result.value == 42
        assert result.runner == "inprocess"
        assert current_security_context() is None

        denied = context.execute(lambda: _require_missing_permission(), key="denied")
        assert denied.ok is False
        assert denied.error_type == "PluginPermissionError"
        assert "data.write" in denied.error

        failed = context.execute(_raise_value_error, key="failed")
        assert failed.ok is False
        assert failed.error_type == "ValueError"
        assert "boom" in failed.error
        assert failed.degraded is False

        fallback = context.execute(_raise_value_error, fallback="safe", key="fallback")
        assert fallback.ok is True
        assert fallback.value == "safe"
        assert fallback.degraded is True
        assert fallback.error_type == "ValueError"

    def test_execute_timeout_and_circuit_breaker(self):
        manifest = _manifest(sandbox=SandboxDeclaration(timeout_ms=80, circuit_breaker_threshold=2, reset_ms=1000))
        context = create_plugin_context(manifest)
        started = time.perf_counter()
        timed_out = context.execute(time.sleep, 0.4, key="slow")
        assert time.perf_counter() - started < 0.35
        assert timed_out.ok is False
        assert timed_out.timed_out is True
        assert timed_out.error_type == "TimeoutError"

        assert context.execute(_raise_runtime_error, key="circuit").ok is False
        assert context.execute(_raise_runtime_error, key="circuit").ok is False
        blocked = context.execute(lambda: "never", key="circuit")
        assert blocked.ok is False
        assert blocked.circuit_open is True
        assert blocked.degraded is True
        degraded = context.execute(lambda: "never", key="circuit", fallback="cached")
        assert degraded.ok is True
        assert degraded.value == "cached"
        assert degraded.circuit_open is True

    def test_execute_remote_subprocess(self):
        context = create_plugin_context(_manifest(permissions=(SANDBOX_SPAWN,)))
        result = context.execute_remote(f"{TARGET_MODULE}:add_one", 41)
        assert result.ok is True
        assert result.value == {"value": 42}
        assert result.runner == "subprocess"

    def test_execute_remote_forwards_args_and_kwargs(self):
        context = create_plugin_context(_manifest(permissions=(SANDBOX_SPAWN,)))
        result = context.execute_remote(f"{TARGET_MODULE}:join_parts", args=("x", "y"), kwargs={"sep": ":"})
        assert result.ok is True
        assert result.value == "x:y"
        assert result.runner == "subprocess"

    def test_execute_remote_denied_without_permission(self):
        context = create_plugin_context(_manifest())
        with pytest.raises(PluginPermissionError):
            context.execute_remote(f"{TARGET_MODULE}:echo", {"a": 1})


class TestEventSubscription:
    """``on_event`` 处理器经沙箱代理执行：插件权限作用域、超时上限、BaseException 隔离与稳定身份."""

    def _context(self, permissions=(EVENT_SUBSCRIBE,), sandbox=None):
        return create_plugin_context(_manifest(permissions=permissions, sandbox=sandbox or SandboxDeclaration()))

    def test_handler_is_judged_in_plugin_scope_not_publisher_scope(self):
        from common.core.plugin.permissions import current_security_context, require_permission

        denied = self._context()
        seen = []
        denied.on_event("acme.ctx.event", lambda event: require_permission("data.read"))
        allowed = self._context(permissions=(EVENT_SUBSCRIBE, "data.read"))
        allowed.on_event(
            "acme.ctx.event",
            lambda event: seen.append(current_security_context() is allowed.security_context),
        )

        # 宿主上下文发布：未声明 data.read 的插件处理器必须按插件作用域判定为失败，而不是全放行。
        assert emit_event("acme.ctx.event") == 1
        assert seen == [True]

    def test_handler_timeout_is_bounded_by_sandbox_policy(self):
        context = self._context(sandbox=SandboxDeclaration(timeout_ms=80))
        context.on_event("acme.ctx.event", lambda _event: time.sleep(0.4))

        started = time.perf_counter()
        delivered = emit_event("acme.ctx.event")

        assert time.perf_counter() - started < 0.35
        assert delivered == 0

    def test_handler_system_exit_is_counted_as_failure_and_isolated(self):
        calls = []

        def exits(_event):
            calls.append("exit")
            raise SystemExit(3)

        context = self._context()
        context.on_event("acme.ctx.event", exits, priority=5)
        context.on_event("acme.ctx.event", lambda event: calls.append("after"))

        report = dispatch_event(DomainEvent(name="acme.ctx.event"))

        assert report.delivered == 1 and report.failed == 1
        assert "EventHandlerFailed" in report.errors[0]
        assert calls == ["exit", "after"]

    def test_handler_failure_does_not_stop_publisher_and_later_events(self):
        state = {"fail": True}
        received = []

        def handler(event):
            if state["fail"]:
                raise ValueError("handler boom")
            received.append(event.payload)

        context = self._context()
        context.on_event("acme.ctx.event", handler)
        assert emit_event("acme.ctx.event", {"n": 1}) == 0
        state["fail"] = False
        assert emit_event("acme.ctx.event", {"n": 2}) == 1
        assert received == [{"n": 2}]

    def test_registered_proxy_has_stable_identity_and_keeps_handler_attributes(self):
        context = self._context()
        peer = create_plugin_context(_manifest(permissions=(EVENT_SUBSCRIBE,)))

        def on_order(event):
            return "ok"

        def inline(event):
            return "ok"

        registered = context.on_event("acme.ctx.event", on_order)
        # 另一个上下文（模拟另一进程）登记同一处理器：身份一致；同一函数内另一个处理器：首行号区分
        peer_registered = peer.on_event("acme.ctx.peer", on_order)
        sibling = peer.on_event("acme.ctx.peer", inline)

        assert registered is not on_order
        assert registered.xadmin_handler_id == f"acme_crm:{on_order.__qualname__}@{on_order.__code__.co_firstlineno}"
        assert registered.xadmin_handler_id == peer_registered.xadmin_handler_id
        assert sibling.xadmin_handler_id != registered.xadmin_handler_id
        assert registered.__qualname__ == on_order.__qualname__
        assert registered.xadmin_handler_target is on_order
        assert (
            handler_identity(on_order)
            == f"{__name__}.TestEventSubscription.test_registered_proxy_has_stable_identity_and_keeps_handler_attributes.<locals>.on_order"
        )
        assert handler_identity(registered) == registered.xadmin_handler_id
        assert [item.handler for item in list_event_handlers("acme.ctx.event")] == [registered]
        context.cleanup()
        peer.cleanup()

    def test_plain_handler_identity_falls_back_to_module_qualname(self):
        calls = []
        register_event_handler("acme.ctx.plain", calls.append)
        try:
            assert handler_identity(calls.append) == "list.append"
            report = dispatch_event(DomainEvent(name="acme.ctx.plain"))
            assert report.delivered_handlers == ("list.append",)
        finally:
            unregister_event_handler("acme.ctx.plain", calls.append)

    def test_same_handler_registered_twice_fails_fast_and_unregister_matches_original(self):
        def handler(_event):
            return None

        context = self._context()
        registered = context.on_event("acme.ctx.event", handler)
        with pytest.raises(ValueError, match="already registered|重复登记"):
            context.on_event("acme.ctx.event", handler)

        # 以原函数撤销也能命中沙箱代理；上下文清理对已撤销的登记幂等。
        assert unregister_event_handler("acme.ctx.event", handler) is True
        assert list_event_handlers("acme.ctx.event") == ()
        assert unregister_event_handler("acme.ctx.event", registered) is False
        assert context.cleanup() == []
        assert context.registered["events"] == 1

    def test_subprocess_mode_worker_proxy_is_registered_as_is_with_identity(self):
        """子进程模式的处理器是持久 worker 代理：不套沙箱代理（避免换线程破坏 worker 重入保护）."""

        context = self._context(sandbox=SandboxDeclaration(mode="subprocess"))

        def worker_proxy(event):
            return "rpc"

        worker_proxy._xadmin_plugin_package = "acme_crm"
        registered = context.on_event("acme.ctx.event", worker_proxy)

        assert registered is worker_proxy
        assert registered.xadmin_handler_id == f"acme_crm:{worker_proxy.__qualname__}"
        assert list_event_handlers("acme.ctx.event")[0].handler is worker_proxy
        assert handler_identity(worker_proxy) == f"acme_crm:{worker_proxy.__qualname__}"
        assert context.cleanup() == []
        assert list_event_handlers("acme.ctx.event") == ()

    def test_cleanup_revokes_sandboxed_handler(self):
        received = []
        context = self._context()
        context.on_event("acme.ctx.event", received.append)
        assert emit_event("acme.ctx.event") == 1
        assert len(received) == 1
        assert context.cleanup() == []
        assert list_event_handlers("acme.ctx.event") == ()
        assert emit_event("acme.ctx.event") == 0
        assert len(received) == 1


def _require_missing_permission():
    from common.core.plugin.permissions import require_permission

    require_permission("data.write")
    return "never"


def _raise_value_error():
    raise ValueError("boom")


def _raise_runtime_error():
    raise RuntimeError("boom")
