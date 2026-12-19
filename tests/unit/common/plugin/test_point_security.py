# -*- coding: utf-8 -*-
"""敏感扩展点宿主显式开启守护：auth.policy / http.interceptor 需 opt-in 才允许插件注册。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from common.core.capability import reset_capabilities
from common.core.events import reset_event_handlers
from common.core.package import SandboxDeclaration, TrustResolver
from common.core.plugin import permissions as perms
from common.core.plugin.container import reset_container
from common.core.plugin.context import create_plugin_context
from common.core.plugin.extension_points import reset_extension_points
from common.core.plugin.hub import get_extension_hub
from common.core.plugin.lifecycle import PluginLoadError, PluginRuntimeManager, reset_plugin_manager
from common.core.plugin.lifecycle_loader import unload_plugin_module
from common.core.plugin.lifecycle_subprocess import stop_record_worker
from common.core.plugin.permissions import PermissionPolicy, PluginPermissionError, reset_permission_audit_hooks
from common.core.plugin.point_security import (
    SENSITIVE_EXTENSION_POINTS_ENV,
    enabled_sensitive_points,
    is_host_opt_in_point,
)
from common.core.plugin.routes import reset_runtime_routes
from common.core.plugin.sandbox import reset_sandbox_manager
from common.core.plugin.standard_points import (
    AUTH_POLICY_POINT,
    HTTP_INTERCEPTOR_POINT,
    MENU_PROVIDER_POINT,
    SEARCH_PROVIDER_POINT,
    STANDARD_EXTENSION_POINTS,
    describe_standard_points,
)
from tests.unit.common.plugin._runtime_plugin_fixtures import write_manifest, write_plugin_source

_MANAGERS: list[PluginRuntimeManager] = []


def _manager() -> PluginRuntimeManager:
    manager = PluginRuntimeManager()
    _MANAGERS.append(manager)
    return manager


def _drop_runtime_modules() -> None:
    for name in [item for item in list(sys.modules) if item.startswith("_xadmin_runtime_plugin_")]:
        unload_plugin_module(name)


def _stop_all_workers() -> None:
    for manager in _MANAGERS:
        for record in manager._records.values():  # noqa: SLF001 测试收尾显式停止持久 worker
            stop_record_worker(record, drop=True)
    _MANAGERS.clear()


def _reset_all() -> None:
    _drop_runtime_modules()
    reset_container()
    reset_extension_points()
    reset_event_handlers()
    reset_capabilities()
    reset_permission_audit_hooks()
    reset_sandbox_manager()
    reset_plugin_manager()
    reset_runtime_routes()
    perms.clear_default_grant_resolver()


@pytest.fixture(autouse=True)
def _clean_plugin_state(monkeypatch):
    monkeypatch.delenv(SENSITIVE_EXTENSION_POINTS_ENV, raising=False)
    _reset_all()
    yield
    _stop_all_workers()
    _reset_all()


def _manifest(package_id="acme-sec", *, permissions=("extension.register",)):
    return SimpleNamespace(
        id=package_id,
        kind="third-party",
        permissions=tuple(permissions),
        sandbox=SandboxDeclaration(mode="inprocess"),
    )


def _third_party_policy(**kwargs):
    return PermissionPolicy(
        grant_resolver=lambda package_id: frozenset({"extension.register"}),
        enforce_grants=True,
        **kwargs,
    )


def _context(package_id="acme-sec", *, policy=None):
    return create_plugin_context(_manifest(package_id), policy=policy or _third_party_policy())


class TestSensitivePointMetadata:
    def test_sensitive_points_declare_host_opt_in_metadata(self):
        expected_risks = {
            AUTH_POLICY_POINT: "critical",
            HTTP_INTERCEPTOR_POINT: "critical",
            MENU_PROVIDER_POINT: "high",
        }
        for point_id, risk in expected_risks.items():
            metadata = STANDARD_EXTENSION_POINTS[point_id].metadata
            assert metadata["security"] == {
                "host_opt_in": True,
                "risk": risk,
                "opt_in_env": SENSITIVE_EXTENSION_POINTS_ENV,
            }
            assert describe_standard_points()[point_id]["metadata"]["security"]["host_opt_in"] is True
            assert is_host_opt_in_point(point_id) is True
            assert is_host_opt_in_point(STANDARD_EXTENSION_POINTS[point_id]) is True
        assert is_host_opt_in_point(SEARCH_PROVIDER_POINT) is False
        assert is_host_opt_in_point(STANDARD_EXTENSION_POINTS[SEARCH_PROVIDER_POINT]) is False


class TestSensitivePointHostOptIn:
    @pytest.mark.parametrize("point_id", [AUTH_POLICY_POINT, HTTP_INTERCEPTOR_POINT, MENU_PROVIDER_POINT])
    def test_third_party_requires_host_opt_in(self, point_id):
        context = _context()
        assert context.security_context.trust_level == "unverified"
        with pytest.raises(PluginPermissionError) as exc_info:
            context.register_extension(point_id, "acme.denied", lambda *args, **kwargs: None)
        assert exc_info.value.code == "XADM-PKG-410"
        assert SENSITIVE_EXTENSION_POINTS_ENV in str(exc_info.value)
        assert "敏感扩展点需要宿主显式开启" in str(exc_info.value)
        assert context.extensions.list_contributions(point_id) == []
        assert context.registered["extensions"] == 0
        context.cleanup()

    def test_verified_third_party_still_requires_host_opt_in(self):
        policy = _third_party_policy(trust_resolver=TrustResolver(verified_ids={"acme-verified"}))
        context = create_plugin_context(_manifest("acme-verified"), policy=policy)
        assert context.security_context.trust_level == "verified"
        with pytest.raises(PluginPermissionError) as exc_info:
            context.register_extension(AUTH_POLICY_POINT, "acme.verified_policy", lambda *args, **kwargs: None)
        assert exc_info.value.code == "XADM-PKG-410"
        assert context.extensions.list_contributions(AUTH_POLICY_POINT) == []
        context.cleanup()

    def test_env_allowlist_enables_only_listed_point(self, monkeypatch):
        monkeypatch.setenv(SENSITIVE_EXTENSION_POINTS_ENV, f"{AUTH_POLICY_POINT},{HTTP_INTERCEPTOR_POINT}")
        assert enabled_sensitive_points() == frozenset({AUTH_POLICY_POINT, HTTP_INTERCEPTOR_POINT})
        monkeypatch.setenv(SENSITIVE_EXTENSION_POINTS_ENV, f" {AUTH_POLICY_POINT} ")
        assert enabled_sensitive_points() == frozenset({AUTH_POLICY_POINT})

        context = _context()
        contribution = context.register_extension(AUTH_POLICY_POINT, "acme.auth", lambda *args, **kwargs: None)
        assert contribution.contribution_id == "acme.auth"
        with pytest.raises(PluginPermissionError) as exc_info:
            context.register_extension(HTTP_INTERCEPTOR_POINT, "acme.http", lambda *args, **kwargs: None)
        assert exc_info.value.code == "XADM-PKG-410"
        assert context.extensions.list_contributions(HTTP_INTERCEPTOR_POINT) == []
        context.cleanup()

    def test_builtin_trust_allows_sensitive_registration(self):
        policy = PermissionPolicy(trust_resolver=TrustResolver(official_ids={"acme-official"}))
        context = create_plugin_context(_manifest("acme-official"), policy=policy)
        assert context.security_context.trust_level == "builtin"
        contribution = context.register_extension(
            HTTP_INTERCEPTOR_POINT, "acme.builtin_http", lambda *args, **kwargs: None
        )
        assert contribution.contribution_id == "acme.builtin_http"
        menu = context.register_extension(MENU_PROVIDER_POINT, "acme.builtin_menu", lambda *args, **kwargs: [])
        assert menu.contribution_id == "acme.builtin_menu"
        context.cleanup()

    def test_dev_mode_policy_allows_sensitive_registration(self):
        context = _context(policy=_third_party_policy(dev_mode=True))
        assert context.security_context.metadata["dev_mode"] is True
        contribution = context.register_extension(AUTH_POLICY_POINT, "acme.dev_auth", lambda *args, **kwargs: None)
        assert contribution.contribution_id == "acme.dev_auth"
        menu = context.register_menu({"name": "acme-dev-menu", "path": "/acme/dev", "meta": {"title": "Dev Menu"}})
        assert menu.startswith("acme-sec.menu")
        context.cleanup()

    def test_env_opt_in_enables_menu_provider(self, monkeypatch):
        monkeypatch.setenv(SENSITIVE_EXTENSION_POINTS_ENV, MENU_PROVIDER_POINT)
        context = _context()
        contribution = context.register_extension(MENU_PROVIDER_POINT, "acme.env_menu", lambda *args, **kwargs: [])
        assert contribution.contribution_id == "acme.env_menu"
        context.cleanup()

    def test_ordinary_point_unaffected_and_host_registration_allowed(self):
        context = _context()
        contribution = context.register_extension(SEARCH_PROVIDER_POINT, "acme.search", lambda *args, **kwargs: [])
        assert contribution.contribution_id == "acme.search"
        context.cleanup()

        hub = get_extension_hub()
        host_contribution = hub.register(AUTH_POLICY_POINT, "host.direct_policy", lambda *args, **kwargs: None)
        assert host_contribution.contribution_id == "host.direct_policy"
        assert hub.registry.list_contributions(AUTH_POLICY_POINT)
        hub.unregister(AUTH_POLICY_POINT, "host.direct_policy")


_SUB_HOST_SENSITIVE_SOURCE = """
import xadmin_host

CALLED = []


def on_enable(ctx):
    CALLED.append(
        xadmin_host.register_extension(
            "core.auth.policy",
            "acme.dynamic_policy",
            "policy",
            priority=0,
            version="1",
            metadata={},
        )
    )


def policy(subject, action, resource, context=None):
    return False
"""


def test_subprocess_host_api_sensitive_registration_rejected(tmp_path):
    package_id = "sub_sensitive"
    root = tmp_path / "pkg"
    write_manifest(root, package_id, permissions=("extension.register",), sandbox={"mode": "subprocess"})
    write_plugin_source(root, _SUB_HOST_SENSITIVE_SOURCE, rel="plugin.py")
    manager = _manager()
    manager.register(root)
    with pytest.raises(PluginLoadError) as exc_info:
        manager.enable(package_id)
    message = str(exc_info.value)
    assert "XADM-PKG-410" in message
    assert "敏感扩展点需要宿主显式开启" in message
    assert manager.extension_registry.list_contributions(AUTH_POLICY_POINT) == []
    manager.unload(package_id)
