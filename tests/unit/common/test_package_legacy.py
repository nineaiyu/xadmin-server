# -*- coding: utf-8 -*-
"""Legacy 适配器守护：内置 app 派生与 v1 plugin.json 映射。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import common.core.package.legacy as legacy
from common.core.package import (
    LEGACY_BUILTIN_APPS,
    BackendDeclaration,
    ContractRef,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    ModuleDeclaration,
    legacy_builtin_manifests,
    legacy_v1_manifests,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

IDENTITY_MODULE_IDS = {
    "core_auth",
    "core_rbac",
    "core_open_credential",
    "ldap",
    "scim",
    "open_platform",
}


def _app_config(label, path, name=None, verbose_name=None):
    return SimpleNamespace(
        label=label,
        name=name or label,
        path=str(path),
        verbose_name=verbose_name if verbose_name is not None else label,
    )


def _write_plugin(root, payload, with_seeds=False):
    directory = root / "plugin_pkg"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plugin.json").write_text(json.dumps(payload), encoding="utf-8")
    if with_seeds:
        (directory / "seeds").mkdir()
        (directory / "seeds" / "manifest.json").write_text("{}", encoding="utf-8")
    return directory


class TestLegacyBuiltinApps:
    def test_builtin_list_has_17_apps_and_covers_installed_xadmin_apps(self):
        assert len(LEGACY_BUILTIN_APPS) == 17
        assert len(set(LEGACY_BUILTIN_APPS)) == 17
        for label in LEGACY_BUILTIN_APPS:
            assert (REPO_ROOT / label / "apps.py").is_file(), label
        from django.apps import apps as django_apps

        installed_xadmin = {
            config.label for config in django_apps.get_app_configs() if (REPO_ROOT / config.label / "apps.py").is_file()
        }
        assert installed_xadmin <= set(LEGACY_BUILTIN_APPS)

    def test_derives_identity_manifest_with_owned_modules(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        settings.VERSION = "5.1.1"
        config = _app_config("identity", tmp_path / "identity", verbose_name="身份域")

        manifests = legacy_builtin_manifests([config])

        assert [manifest.id for manifest in manifests] == ["identity"]
        manifest = manifests[0]
        assert manifest.name == "身份域"
        assert manifest.version == "5.1.1"
        assert manifest.kind == "official"
        assert manifest.host == ""
        assert manifest.requires == ()
        assert manifest.contracts == ContractsDeclaration()
        assert manifest.backend == BackendDeclaration(apps=("identity",))
        assert manifest.frontend == FrontendDeclaration()
        assert manifest.seeds == ()
        assert manifest.data == DataDeclaration()
        assert manifest.root == tmp_path / "identity"
        assert {module.id for module in manifest.modules} == IDENTITY_MODULE_IDS
        assert all(module.owner == "identity" for module in manifest.modules)
        core_auth = next(module for module in manifest.modules if module.id == "core_auth")
        assert core_auth.name == "身份与访问（登录/注册/重置/会话/MFA/第三方登录）"
        assert core_auth.level == "core"

    def test_module_mapping_preserves_ws_and_depends(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        config = _app_config("dataset", tmp_path / "dataset")

        manifest = legacy_builtin_manifests([config])[0]

        analysis = next(module for module in manifest.modules if module.id == "analysis")
        assert analysis.level == "optional"
        assert "^/ws/screen/" in analysis.ws
        assert "^/api/dataset/datasets" in analysis.routes
        assert "DataDashboard" in analysis.menus

    def test_seeds_declared_when_app_has_seed_manifest(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        app_dir = tmp_path / "audit"
        (app_dir / "seeds").mkdir(parents=True)
        (app_dir / "seeds" / "manifest.json").write_text("{}", encoding="utf-8")
        config = _app_config("audit", app_dir)

        manifest = legacy_builtin_manifests([config])[0]

        assert manifest.seeds == ("seeds",)
        assert {module.id for module in manifest.modules} == {"core_log", "datamask"}

    def test_skips_apps_with_existing_v2_or_v1_manifest(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        v2_dir = tmp_path / "identity"
        v2_dir.mkdir()
        (v2_dir / "xadmin.json").write_text("{}", encoding="utf-8")
        v1_dir = tmp_path / "file"
        v1_dir.mkdir()
        (v1_dir / "plugin.json").write_text("{}", encoding="utf-8")

        manifests = legacy_builtin_manifests([_app_config("identity", v2_dir), _app_config("file", v1_dir)])

        assert manifests == []

    def test_skips_non_xadmin_third_party_apps(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        configs = [
            _app_config("rest_framework", tmp_path / "rest_framework"),
            _app_config("captcha", tmp_path / "captcha"),
        ]

        manifests = legacy_builtin_manifests(configs)

        assert [manifest.id for manifest in manifests] == ["captcha"]

    def test_derives_app_declared_modules_with_owner(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        config = _app_config("demo", tmp_path / "demo", name="demo")

        manifest = legacy_builtin_manifests([config])[0]

        demo_module = next(module for module in manifest.modules if module.id == "demo")
        assert demo_module.owner == "demo"
        assert demo_module.level == "optional"
        assert "DemoBook" in demo_module.menus

    def test_xadmin_apps_uncovered_app_is_derived(self, tmp_path, settings):
        settings.XADMIN_APPS = ["acme_ext"]
        config = _app_config("acme_ext", tmp_path / "acme_ext")

        manifests = legacy_builtin_manifests([config])

        assert [manifest.id for manifest in manifests] == ["acme_ext"]
        assert manifests[0].kind == "official"
        assert manifests[0].backend == BackendDeclaration(apps=("acme_ext",))

    def test_xadmin_apps_without_app_config_is_derived(self, settings):
        settings.XADMIN_APPS = ["ghost_app"]

        manifests = legacy_builtin_manifests([])

        assert [manifest.id for manifest in manifests] == ["ghost_app"]
        assert manifests[0].backend == BackendDeclaration(apps=("ghost_app",))
        assert manifests[0].root == Path()

    def test_missing_version_falls_back_to_zero(self, tmp_path, settings):
        settings.XADMIN_APPS = []
        settings.VERSION = ""

        manifest = legacy_builtin_manifests([_app_config("captcha", tmp_path / "captcha")])[0]

        assert manifest.version == "0.0.0"


class TestLegacyV1Manifests:
    V1_PAYLOAD = {
        "id": "my_plugin",
        "name": "My Plugin",
        "version": "0.1.0",
        "description": "演示插件",
        "host": ">=5.1,<6",
        "apps": ["my_plugin"],
        "frontend": {"extensions": "my-plugin"},
        "contracts": ["get_active_superuser_queryset", "guarded_models"],
        "modules": ["my_plugin", "my_extra"],
        "requires": ["xadmin-core>=5.1,<6"],
    }

    def test_maps_v1_manifest_to_v2(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, self.V1_PAYLOAD, with_seeds=True)
        monkeypatch.setattr(legacy, "iter_manifest_files", lambda: iter([("my_plugin", directory / "plugin.json")]))

        manifests = legacy_v1_manifests()

        assert len(manifests) == 1
        manifest = manifests[0]
        assert manifest.id == "my_plugin"
        assert manifest.name == "My Plugin"
        assert manifest.version == "0.1.0"
        assert manifest.description == "演示插件"
        assert manifest.host == ">=5.1,<6"
        assert manifest.kind == "third-party"
        assert manifest.requires == ("xadmin-core>=5.1,<6",)
        assert manifest.contracts == ContractsDeclaration(
            provides=(ContractRef("get_active_superuser_queryset", "1"), ContractRef("guarded_models", "1"))
        )
        assert manifest.modules == (
            ModuleDeclaration(id="my_plugin", level="optional"),
            ModuleDeclaration(id="my_extra", level="optional"),
        )
        assert manifest.backend == BackendDeclaration(apps=("my_plugin",))
        assert manifest.frontend == FrontendDeclaration(mode="bundled", extensions="my-plugin")
        assert manifest.seeds == ("seeds",)
        assert manifest.data == DataDeclaration()
        assert (manifest.sdk_backend, manifest.sdk_frontend) == ("", "")
        assert manifest.root == directory

    def test_seeds_empty_without_seed_directory(self, tmp_path, monkeypatch):
        directory = _write_plugin(tmp_path, self.V1_PAYLOAD, with_seeds=False)
        monkeypatch.setattr(legacy, "iter_manifest_files", lambda: iter([("my_plugin", directory / "plugin.json")]))

        manifest = legacy_v1_manifests()[0]

        assert manifest.seeds == ()

    def test_frontend_extensions_defaults_to_empty_string(self, tmp_path, monkeypatch):
        payload = dict(self.V1_PAYLOAD)
        payload["frontend"] = {}
        directory = _write_plugin(tmp_path, payload)
        monkeypatch.setattr(legacy, "iter_manifest_files", lambda: iter([("my_plugin", directory / "plugin.json")]))

        manifest = legacy_v1_manifests()[0]

        assert manifest.frontend == FrontendDeclaration(mode="bundled", extensions="")

    def test_broken_v1_manifest_is_skipped(self, tmp_path, monkeypatch):
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "plugin.json").write_text("{not json", encoding="utf-8")
        valid_dir = _write_plugin(tmp_path, self.V1_PAYLOAD)
        monkeypatch.setattr(
            legacy,
            "iter_manifest_files",
            lambda: iter(
                [
                    ("broken_plugin", broken / "plugin.json"),
                    ("my_plugin", valid_dir / "plugin.json"),
                ]
            ),
        )

        manifests = legacy_v1_manifests()

        assert [manifest.id for manifest in manifests] == ["my_plugin"]

    def test_no_v1_manifests_returns_empty(self, monkeypatch):
        monkeypatch.setattr(legacy, "iter_manifest_files", lambda: iter([]))

        assert legacy_v1_manifests() == []


@pytest.mark.parametrize("label", ["ai", "approval", "system", "task", "message"])
def test_builtin_app_derivation_smoke(tmp_path, settings, label):
    settings.XADMIN_APPS = []
    manifests = legacy_builtin_manifests([_app_config(label, tmp_path / label)])
    assert manifests[0].id == label
    assert manifests[0].modules
    assert all(module.owner == label for module in manifests[0].modules)
