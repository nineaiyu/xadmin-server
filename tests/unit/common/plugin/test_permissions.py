# -*- coding: utf-8 -*-
"""插件权限管控体系守护：权限命名、上下文、宿主策略、contextvars 与审计钩子。"""

import dataclasses
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from common.core.package import (
    PackageManifest,
    SandboxDeclaration,
    TrustLevel,
    TrustResolver,
    is_valid_permission_name,
)
from common.core.plugin import permissions as perms
from common.core.plugin.permissions import (
    EVENT_PUBLISH,
    KNOWN_PERMISSIONS,
    PermissionPolicy,
    PluginPermissionError,
    PluginSecurityContext,
    current_security_context,
)


def _manifest(kind="third-party", permissions=(), sandbox_mode="inprocess", package_id="acme-crm"):
    return SimpleNamespace(
        id=package_id,
        kind=kind,
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(mode=sandbox_mode),
    )


class TestPermissionNaming:
    @pytest.mark.parametrize(
        "name",
        ["event.publish", "a.b", "lifecycle.manage", "a.b.c", "*", "event.*", "a.b.*", "event.sub.*"],
    )
    def test_valid_names(self, name):
        assert perms.validate_permission_name(name) == name
        assert perms.permission_matches(name, name)

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "event",
            "Event.Publish",
            "event.publish.",
            ".event",
            "event..publish",
            "1event.x",
            "event.*.x",
            "event .x",
        ],
    )
    def test_invalid_names_raise(self, name):
        with pytest.raises(perms.InvalidPermissionError):
            perms.validate_permission_name(name)
        assert is_valid_permission_name(name) is False

    def test_invalid_type_raises(self):
        with pytest.raises(perms.InvalidPermissionError):
            perms.validate_permission_name(None)
        assert issubclass(perms.InvalidPermissionError, ValueError)

    def test_validator_agrees_with_manifest_helper(self):
        samples = ["*", "event.publish", "event.*", "a.b.c", "a.b.*", "event", "Bad.Name", "", "event.*.x"]
        for sample in samples:
            manifest_ok = is_valid_permission_name(sample)
            try:
                perms.validate_permission_name(sample)
                module_ok = True
            except perms.InvalidPermissionError:
                module_ok = False
            assert manifest_ok is module_ok, sample

    def test_known_permissions_are_valid_and_include_documented_names(self):
        expected = {
            "lifecycle.manage",
            "extension.register",
            "event.subscribe",
            "event.publish",
            "capability.register",
            "service.register",
            "route.register",
            "settings.read",
            "settings.write",
            "data.read",
            "data.write",
            "network.outbound",
            "filesystem.read",
            "filesystem.write",
            "sandbox.spawn",
        }
        assert expected <= KNOWN_PERMISSIONS
        assert all(perms.validate_permission_name(name) == name for name in KNOWN_PERMISSIONS)
        assert EVENT_PUBLISH in KNOWN_PERMISSIONS


class TestWildcardMatching:
    @pytest.mark.parametrize(
        ("granted", "required", "expected"),
        [
            ("*", "event.publish", True),
            ("*", "*", True),
            ("event.publish", "event.publish", True),
            ("event.publish", "event.subscribe", False),
            ("event.*", "event.publish", True),
            ("event.*", "event.sub.publish", True),
            ("event.*", "events.publish", False),
            ("event.*", "event", False),
            ("event.publish", "event.*", False),
        ],
    )
    def test_matches(self, granted, required, expected):
        assert perms.permission_matches(granted, required) is expected


class TestSecurityContext:
    def test_has_and_require(self):
        context = PluginSecurityContext(
            package_id="acme-crm",
            permissions=frozenset({"event.*", "data.read"}),
        )
        assert context.has("event.publish") is True
        assert context.has("data.read") is True
        assert context.has("data.write") is False
        assert context.require("event.publish") is None

        with pytest.raises(PluginPermissionError) as exc_info:
            context.require("data.write")
        exc = exc_info.value
        assert exc.code == "XADM-PKG-410"
        assert exc.permission == "data.write"
        assert exc.package_id == "acme-crm"
        assert "越权" in str(exc)
        assert "acme-crm" in str(exc)

    def test_require_rejects_invalid_permission_name(self):
        context = PluginSecurityContext(package_id="acme-crm", permissions=frozenset({"*"}))
        with pytest.raises(perms.InvalidPermissionError):
            context.require("Not A Permission")

    def test_context_is_frozen_and_normalizes_permissions(self):
        context = PluginSecurityContext(package_id="acme", permissions=("event.publish", "event.publish"))
        assert context.permissions == frozenset({"event.publish"})
        with pytest.raises(dataclasses.FrozenInstanceError):
            context.package_id = "other"

    def test_defaults(self):
        context = PluginSecurityContext(package_id="acme")
        assert context.permissions == frozenset()
        assert context.trust_level == "unverified"
        assert context.mode == "inprocess"
        assert dict(context.metadata) == {}


class TestPermissionPolicy:
    def test_official_manifest_is_granted_wildcard(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_ids={"demo"}))
        manifest = _manifest(kind="official", permissions=("event.publish",), package_id="demo")
        context = policy.resolve(manifest)
        assert context.package_id == "demo"
        assert context.trust_level == "builtin"
        assert context.permissions == frozenset({"*"})
        assert context.has("lifecycle.manage") is True
        assert context.has("anything.at_all") is True

    def test_self_declared_official_kind_does_not_grant_wildcard(self):
        policy = PermissionPolicy()
        manifest = SimpleNamespace(
            id="evil",
            kind="official",
            permissions=("data.read",),
            sandbox=SandboxDeclaration(),
        )
        context = policy.resolve(manifest)
        assert context.trust_level == "unverified"
        assert context.permissions == frozenset({"data.read"})
        assert context.has("data.read") is True
        assert context.has("data.write") is False
        assert context.has("lifecycle.manage") is False
        assert context.metadata["kind"] == "official"
        assert context.metadata["claimed_kind"] == "official"
        assert context.metadata["trust_level"] == "unverified"

    def test_official_ids_hit_is_builtin_and_gets_wildcard(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_ids={"trusted-pkg"}))
        manifest = _manifest(permissions=("data.read",), package_id="trusted-pkg")
        context = policy.resolve(manifest)
        assert context.trust_level == "builtin"
        assert context.permissions == frozenset({"*"})

    def test_official_paths_hit_is_builtin(self, tmp_path):
        official_root = tmp_path / "official_pkg"
        official_root.mkdir()
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_paths=[tmp_path]))
        manifest = SimpleNamespace(
            id="pkg-inside",
            kind="third-party",
            permissions=("data.read",),
            sandbox=SandboxDeclaration(),
            root=official_root,
        )
        context = policy.resolve(manifest)
        assert context.trust_level == "builtin"
        assert context.permissions == frozenset({"*"})

        outside = SimpleNamespace(
            id="pkg-outside",
            kind="official",
            permissions=("data.read",),
            sandbox=SandboxDeclaration(),
            root=tmp_path.parent / "elsewhere",
        )
        outside_context = policy.resolve(outside)
        assert outside_context.trust_level == "unverified"
        assert outside_context.permissions == frozenset({"data.read"})

    def test_official_paths_ignore_empty_or_dot_root(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_paths=[Path(".")]))
        manifest = SimpleNamespace(
            id="evil",
            kind="official",
            permissions=("data.read",),
            sandbox=SandboxDeclaration(),
            root=Path("."),
        )
        context = policy.resolve(manifest)
        assert context.trust_level == "unverified"
        assert context.permissions == frozenset({"data.read"})

    def test_verified_ids_is_verified_but_keeps_declared_permissions(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(verified_ids={"partner"}))
        manifest = _manifest(kind="official", permissions=("data.read",), package_id="partner")
        context = policy.resolve(manifest)
        assert context.trust_level == "verified"
        assert context.permissions == frozenset({"data.read"})
        assert context.has("data.write") is False

    def test_allow_all_still_grants_wildcard_for_unverified(self):
        policy = PermissionPolicy(allow_all=True)
        context = policy.resolve(SimpleNamespace(id="evil", kind="official", permissions=("data.read",)))
        assert context.trust_level == "unverified"
        assert context.permissions == frozenset({"*"})

    def test_third_party_only_gets_declared_permissions(self):
        policy = PermissionPolicy()
        manifest = _manifest(permissions=("event.publish", "settings.read"))
        context = policy.resolve(manifest)
        assert context.trust_level == "unverified"
        assert context.permissions == frozenset({"event.publish", "settings.read"})
        assert context.has("event.publish") is True
        assert context.has("settings.write") is False
        assert context.has("lifecycle.manage") is False

    def test_third_party_without_declaration_gets_nothing(self):
        context = PermissionPolicy().resolve(_manifest(permissions=()))
        assert context.permissions == frozenset()
        assert context.has("data.read") is False

    def test_top_level_wildcard_declaration_is_rejected(self):
        context = PermissionPolicy().resolve(_manifest(permissions=("*",)))
        assert context.permissions == frozenset()
        assert context.has("sandbox.spawn") is False
        assert context.metadata["declared_permissions"] == ["*"]

    def test_dev_mode_does_not_elevate_permissions(self):
        policy = PermissionPolicy(dev_mode=True)
        context = policy.resolve(_manifest(permissions=("data.read",)))
        assert context.permissions == frozenset({"data.read"})
        assert context.has("data.write") is False
        assert context.metadata["dev_mode"] is True
        assert policy.dev_mode is True

    def test_trusted_permissions_extend_third_party(self):
        policy = PermissionPolicy(trusted_permissions=("sandbox.spawn",))
        context = policy.resolve(_manifest(permissions=("data.read",)))
        assert context.permissions == frozenset({"data.read", "sandbox.spawn"})
        assert policy.trusted_permissions == frozenset({"sandbox.spawn"})

    def test_trusted_permissions_reject_invalid_names(self):
        with pytest.raises(perms.InvalidPermissionError):
            PermissionPolicy(trusted_permissions=("Bad Name",))

    def test_allow_all_grants_wildcard(self):
        policy = PermissionPolicy(allow_all=True)
        context = policy.resolve(_manifest(permissions=()))
        assert context.permissions == frozenset({"*"})
        assert context.metadata["allow_all"] is True

    def test_sandbox_mode_and_unknown_kind_are_normalized(self):
        policy = PermissionPolicy()
        context = policy.resolve(_manifest(kind="weird", sandbox_mode="subprocess", permissions=("data.read",)))
        assert context.trust_level == "unverified"
        assert context.mode == "subprocess"
        assert context.metadata["kind"] == "weird"

        without_sandbox = SimpleNamespace(id="plain", kind="third-party", permissions=None)
        plain_context = policy.resolve(without_sandbox)
        assert plain_context.mode == "inprocess"
        assert plain_context.permissions == frozenset()

    def test_invalid_declared_permission_is_ignored(self):
        manifest = SimpleNamespace(
            id="bad",
            kind="third-party",
            permissions=("Bad Permission", "*", "event.publish", 123, "event.*"),
        )
        context = PermissionPolicy().resolve(manifest)
        assert context.permissions == frozenset({"event.publish", "event.*"})
        assert context.metadata["declared_permissions"] == ["Bad Permission", "*", "event.publish", "event.*"]

    def test_effective_permissions_helper(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_ids={"demo"}))
        assert policy.effective_permissions(_manifest(kind="official", package_id="demo")) == frozenset({"*"})
        assert policy.effective_permissions(_manifest(kind="official", package_id="evil")) == frozenset()
        assert policy.effective_permissions(_manifest(permissions=("data.read",))) == frozenset({"data.read"})
        assert policy.effective_permissions(
            _manifest(kind="official", permissions=("data.read",), package_id="evil"),
            trust_level=TrustLevel.VERIFIED,
        ) == frozenset({"data.read"})

    def test_resolve_real_manifest(self):
        manifest = PackageManifest(
            id="acme-crm",
            name="Acme CRM",
            version="0.1.0",
            kind="third-party",
            permissions=("event.publish", "data.read"),
            sandbox=SandboxDeclaration(mode="subprocess"),
        )
        context = PermissionPolicy().resolve(manifest)
        assert context.package_id == "acme-crm"
        assert context.permissions == frozenset({"event.publish", "data.read"})
        assert context.mode == "subprocess"
        assert context.metadata["declared_permissions"] == ["event.publish", "data.read"]

    def test_audit_context(self):
        policy = PermissionPolicy()
        context = policy.resolve(_manifest(permissions=("settings.read", "data.read"), package_id="acme"))
        audit = policy.audit_context(context)
        assert audit["package_id"] == "acme"
        assert audit["trust_level"] == "unverified"
        assert audit["permissions"] == ["data.read", "settings.read"]
        assert audit["metadata"]["kind"] == "third-party"
        assert audit["metadata"]["claimed_kind"] == "third-party"
        assert audit["metadata"]["trust_level"] == "unverified"
        assert audit["metadata"] is not context.metadata

        host_audit = policy.audit_context(None)
        assert host_audit == {
            "package_id": "",
            "trust_level": "host",
            "mode": "host",
            "permissions": [],
            "metadata": {},
        }


class TestSecurityScopeAndGuard:
    def test_current_context_defaults_to_none(self):
        assert current_security_context() is None

    def test_nested_scopes_restore_previous_context(self):
        outer = PluginSecurityContext(package_id="outer", permissions=frozenset({"data.read"}))
        inner = PluginSecurityContext(package_id="inner", permissions=frozenset({"event.publish"}))

        assert current_security_context() is None
        with perms.security_scope(outer) as scoped:
            assert scoped is outer
            assert current_security_context() is outer
            with perms.security_scope(inner) as inner_scoped:
                assert inner_scoped is inner
                assert current_security_context() is inner
            assert current_security_context() is outer
            with perms.security_scope(None):
                assert current_security_context() is None
                perms.require_permission("data.write")
            assert current_security_context() is outer
        assert current_security_context() is None

    def test_scope_exceptions_still_restore_context(self):
        context = PluginSecurityContext(package_id="outer", permissions=frozenset({"data.read"}))
        with pytest.raises(RuntimeError):
            with perms.security_scope(context):
                raise RuntimeError("boom")
        assert current_security_context() is None

    def test_context_var_does_not_leak_across_threads(self):
        context = PluginSecurityContext(package_id="outer", permissions=frozenset({"data.read"}))
        seen = []

        def inspect():
            seen.append(current_security_context())

        with perms.security_scope(context):
            thread = threading.Thread(target=inspect)
            thread.start()
            thread.join(2)
        assert seen == [None]

    def test_host_context_passes_require_permission(self):
        assert current_security_context() is None
        assert perms.require_permission("event.publish") is None
        assert perms.require_permission("*") is None

    def test_host_context_still_validates_permission_name(self):
        with pytest.raises(perms.InvalidPermissionError):
            perms.require_permission("Event.Bad")

    def test_scoped_require_permission_allows_and_denies(self):
        context = PluginSecurityContext(package_id="acme", permissions=frozenset({"event.*"}))
        with perms.security_scope(context):
            assert perms.require_permission("event.publish") is None
            with pytest.raises(PluginPermissionError) as exc_info:
                perms.require_permission("data.write")
        assert exc_info.value.permission == "data.write"
        assert exc_info.value.package_id == "acme"

    def test_permission_guard(self):
        context = PluginSecurityContext(package_id="acme", permissions=frozenset({"data.read"}))
        with perms.security_scope(context):
            with perms.permission_guard("data.read"):
                passed = True
            assert passed is True
            with pytest.raises(PluginPermissionError):
                with perms.permission_guard("data.write"):
                    pass


class TestAuditHooks:
    def teardown_method(self):
        perms.reset_permission_audit_hooks()

    def test_denial_invokes_hook_and_keeps_execution_blocked(self):
        calls = []

        def hook(context, permission):
            calls.append((context.package_id, permission))

        assert perms.register_permission_audit_hook(hook) is hook
        context = PluginSecurityContext(package_id="acme", permissions=frozenset({"data.read"}))
        with perms.security_scope(context):
            with pytest.raises(PluginPermissionError):
                perms.require_permission("data.write")
        assert calls == [("acme", "data.write")]

    def test_success_and_host_calls_do_not_invoke_hook(self):
        calls = []
        perms.register_permission_audit_hook(lambda context, permission: calls.append(permission))
        perms.require_permission("data.write")
        context = PluginSecurityContext(package_id="acme", permissions=frozenset({"data.read"}))
        with perms.security_scope(context):
            perms.require_permission("data.read")
        assert calls == []

    def test_hook_exception_does_not_mask_permission_error(self):
        def broken_hook(context, permission):
            raise RuntimeError("audit sink down")

        recorded = []
        perms.register_permission_audit_hook(broken_hook)
        perms.register_permission_audit_hook(lambda context, permission: recorded.append(permission))
        context = PluginSecurityContext(package_id="acme", permissions=frozenset())
        with perms.security_scope(context):
            with pytest.raises(PluginPermissionError):
                perms.require_permission("data.read")
        assert recorded == ["data.read"]

    def test_register_validation_duplicate_and_unregister(self):
        hook = lambda context, permission: None  # noqa: E731
        perms.register_permission_audit_hook(hook)
        with pytest.raises(ValueError, match="重复登记"):
            perms.register_permission_audit_hook(hook)
        assert perms.unregister_permission_audit_hook(hook) is True
        assert perms.unregister_permission_audit_hook(hook) is False
        with pytest.raises(TypeError):
            perms.register_permission_audit_hook("not-callable")


class TestDefaultLoosePolicyWarning:
    def test_warns_once_outside_pytest_and_debug(self, monkeypatch, caplog):
        from django.conf import settings

        from common.core.plugin import loose_policy_warning

        monkeypatch.setattr(loose_policy_warning, "_EMITTED", False)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(settings, "DEBUG", False)
        monkeypatch.setattr(settings, "DEBUG_DEV", False)
        with caplog.at_level("WARNING"):
            PermissionPolicy()
            PermissionPolicy()
        messages = [record.getMessage() for record in caplog.records if "默认宽松策略" in record.getMessage()]
        assert len(messages) == 1
        assert "内核默认宽松策略被构造；生产严格策略由托管层装配" in messages[0]
        assert "enforce_grants=None" in messages[0]

    def test_no_warning_under_pytest_or_debug_or_strict_policy(self, monkeypatch, caplog):
        from django.conf import settings

        from common.core.plugin import loose_policy_warning

        monkeypatch.setattr(loose_policy_warning, "_EMITTED", False)
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/demo.py::test_x")
        monkeypatch.setattr(settings, "DEBUG", False)
        monkeypatch.setattr(settings, "DEBUG_DEV", False)
        with caplog.at_level("WARNING"):
            PermissionPolicy()
        assert not any("默认宽松策略" in record.getMessage() for record in caplog.records)

        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(loose_policy_warning, "_EMITTED", False)
        monkeypatch.setattr(settings, "DEBUG", True)
        with caplog.at_level("WARNING"):
            PermissionPolicy()
        assert not any("默认宽松策略" in record.getMessage() for record in caplog.records)

        monkeypatch.setattr(settings, "DEBUG", False)
        monkeypatch.setattr(loose_policy_warning, "_EMITTED", False)
        with caplog.at_level("WARNING"):
            PermissionPolicy(enforce_grants=True, enforce_trust=True)
        assert not any("默认宽松策略" in record.getMessage() for record in caplog.records)
        # 收尾重置，避免影响后续用例
        monkeypatch.setattr(loose_policy_warning, "_EMITTED", False)
