# -*- coding: utf-8 -*-
"""devtools 契约缝（``plugin_runtime_admin``）与授权门面守护测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

import devtools
import devtools.contracts as contracts_module
from common.core.package import ContractRef, load_package_manifest
from devtools.contracts import plugin_runtime_admin
from devtools.models import PackageInstallation, RuntimePluginControl
from devtools.services import plugin_control_plane
from devtools.services.plugin_runtime_admin import (
    list_installed_packages,
    list_package_grants,
    list_runtime_plugins,
    package_signature_policy,
    record_plugin_audit,
    runtime_install_archive,
    runtime_remove_archive,
    runtime_rollback,
    runtime_status,
    runtime_upgrade_archive,
    set_package_grants,
    trusted_keys,
)

EXPECTED_EXPORTS = (
    "list_installed_packages",
    "list_package_grants",
    "list_runtime_plugins",
    "package_signature_policy",
    "record_plugin_audit",
    "runtime_install_archive",
    "runtime_remove_archive",
    "runtime_rollback",
    "runtime_status",
    "runtime_upgrade_archive",
    "set_package_grants",
    "trusted_keys",
)


class TestContractsSeam:
    def test_lazy_module_and_function_exports_exist(self):
        assert plugin_runtime_admin is contracts_module.plugin_runtime_admin
        for name in EXPECTED_EXPORTS:
            assert callable(getattr(plugin_runtime_admin, name))
            assert getattr(contracts_module, name) is getattr(plugin_runtime_admin, name)
        assert "plugin_runtime_admin" in dir(contracts_module)
        assert callable(runtime_install_archive)
        assert callable(runtime_upgrade_archive)
        assert callable(runtime_rollback)
        assert callable(runtime_remove_archive)
        assert callable(runtime_status)
        assert callable(list_installed_packages)
        assert callable(list_runtime_plugins)
        assert callable(trusted_keys)
        assert callable(package_signature_policy)
        assert callable(record_plugin_audit)
        assert callable(list_package_grants)
        assert callable(set_package_grants)

    def test_unknown_contract_attribute_raises(self):
        with pytest.raises(AttributeError):
            _ = contracts_module.not_a_real_contract

    def test_devtools_manifest_declares_contract_provider(self):
        manifest_path = Path(devtools.__file__).resolve().parent / "xadmin.json"
        manifest = load_package_manifest(manifest_path)
        assert ContractRef(name="plugin_runtime_admin", version="1") in manifest.contracts.provides

    def test_trust_helpers_return_current_policy_and_keys(self):
        assert package_signature_policy() in {"signed-only", "allow-unsigned"}
        assert isinstance(trusted_keys(), dict)


class TestPackageGrants:
    @pytest.mark.django_db
    def test_set_package_grants_adds_removes_and_bumps_generation(self):
        plugin_control_plane.record_installation("acme", version="1.0.0")
        before = int(RuntimePluginControl.objects.get_or_create(pk=1)[0].permission_generation)

        grants = set_package_grants("acme", ["data.read", "extension.register"], actor="admin", reason="review")
        assert [item["permission"] for item in grants] == ["data.read", "extension.register"]
        assert all(item["granted_by"] == "admin" for item in grants)
        assert all(item["reason"] == "review" for item in grants)
        after_add = int(RuntimePluginControl.objects.get(pk=1).permission_generation)
        assert after_add > before
        assert int(PackageInstallation.objects.get(package_id="acme").permission_generation) == after_add

        replaced = set_package_grants("acme", ["extension.register", "network.outbound"], actor="admin2")
        assert [item["permission"] for item in replaced] == ["extension.register", "network.outbound"]
        after_replace = int(RuntimePluginControl.objects.get(pk=1).permission_generation)
        assert after_replace > after_add
        assert int(PackageInstallation.objects.get(package_id="acme").permission_generation) == after_replace

        cleared = set_package_grants("acme", [], actor="admin2", reason="cleanup")
        assert cleared == []
        after_clear = int(RuntimePluginControl.objects.get(pk=1).permission_generation)
        assert after_clear > after_replace
        assert int(PackageInstallation.objects.get(package_id="acme").permission_generation) == after_clear

    @pytest.mark.django_db
    def test_set_package_grants_validates_permission_names(self):
        plugin_control_plane.record_installation("acme", version="1.0.0")
        for bad in (["*"], ["invalid"], [""]):
            with pytest.raises(ValueError):
                set_package_grants("acme", bad)
        with pytest.raises(ValueError):
            set_package_grants("", ["extension.register"])
        assert list_package_grants("acme") == []

    @pytest.mark.django_db
    def test_grants_http_endpoints_require_permission_and_replace(self, api_client, normal_user, role, menu_factory):
        plugin_control_plane.record_installation("acme", version="1.0.0")
        api_client.force_authenticate(user=normal_user)

        forbidden = api_client.get("/api/xadmin/plugins/acme/grants")
        assert forbidden.status_code == 403

        list_perm = menu_factory(
            "listGrants:SystemPlugin", path="api/xadmin/plugins/(?P<pk>[^/.]+)/grants$", method="GET"
        )
        update_perm = menu_factory(
            "updateGrants:SystemPlugin", path="api/xadmin/plugins/(?P<pk>[^/.]+)/grants$", method="PUT"
        )
        role.menu.add(list_perm, update_perm)

        listed = api_client.get("/api/xadmin/plugins/acme/grants")
        assert listed.status_code == 200
        assert listed.data["code"] == 1000
        assert listed.data["data"] == {"ok": True, "package_id": "acme", "grants": [], "problems": []}

        updated = api_client.put(
            "/api/xadmin/plugins/acme/grants",
            {"permissions": ["extension.register"], "reason": "从市场安装"},
            format="json",
        )
        assert updated.status_code == 200
        assert updated.data["code"] == 1000
        assert [item["permission"] for item in updated.data["data"]["grants"]] == ["extension.register"]

        cleared = api_client.put("/api/xadmin/plugins/acme/grants", {"permissions": []}, format="json")
        assert cleared.status_code == 200
        assert cleared.data["data"]["grants"] == []

        invalid = api_client.put("/api/xadmin/plugins/acme/grants", {"permissions": ["*"]}, format="json")
        assert invalid.status_code == 400
        assert invalid.data["code"] == 1001
        assert invalid.data["data"]["problems"][0]["code"] == "XADM-PKG-103"

        missing = api_client.get("/api/xadmin/plugins/ghost/grants")
        assert missing.status_code == 404
        assert missing.data["data"]["problems"][0]["code"] == "XADM-PKG-301"
