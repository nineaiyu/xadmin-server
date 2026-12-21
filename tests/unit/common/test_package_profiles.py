# -*- coding: utf-8 -*-
"""包级 profile 快捷档（``PACKAGE_PROFILE``）解析、合并、校验与配置契约守护。"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from common.core.package import (
    ASSEMBLY_CORE,
    ASSEMBLY_OPTIONAL,
    DEFAULT_PACKAGE_PROFILE,
    PACKAGE_PROFILES,
    BackendDeclaration,
    PackageManifest,
    assemble_installed_apps,
    list_package_profiles,
    load_official_packages,
    merge_package_disable,
    profile_env,
    resolve_package_profile,
    validate_package_profile,
)
from common.settings_contract import KERNEL_SETTINGS
from server.conf import Config
from server.const import CONFIG
from server.settings import apps as apps_module
from server.settings import base as settings_base

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER_CONFIG_SH = REPO_ROOT.parent / "xadmin-installer" / "scripts" / "config.sh"
INSTALLER_CONFIG_EXAMPLE = REPO_ROOT.parent / "xadmin-installer" / "config-example.txt"
OPTIONAL_IDS = (
    "open_platform",
    "integrations",
    "message",
    "dataset",
    "ai",
    "approval",
    "plugin_market",
    "ldap",
    "ops_monitor",
    "datamask",
)
STANDARD_IDS = ("open_platform", "integrations")


def _manifest(package_id, assembly, *, order=10, requires=()):
    class_name = "".join(part.capitalize() for part in package_id.split("_"))
    return PackageManifest(
        id=package_id,
        name=package_id,
        version="1.0.0",
        kind="official",
        requires=tuple(requires),
        backend=BackendDeclaration(
            apps=(package_id,),
            app_configs=(f"{package_id}.apps.{class_name}Config",),
            assembly=assembly,
            order=order,
        ),
    )


@pytest.fixture(scope="module")
def shipped():
    return load_official_packages(REPO_ROOT)


class TestProfileMapping:
    def test_profile_names_are_stable_and_ordered(self):
        assert list_package_profiles() == ("full", "standard", "minimal")
        assert tuple(PACKAGE_PROFILES) == list_package_profiles()
        assert DEFAULT_PACKAGE_PROFILE == "full"

    def test_full_and_standard_mapping(self):
        assert resolve_package_profile("full") == ()
        assert resolve_package_profile("standard") == STANDARD_IDS
        assert resolve_package_profile(" Standard ") == STANDARD_IDS

    def test_minimal_disables_all_shipped_optional_packages(self, shipped):
        optional_ids = {package.id for package in shipped if package.backend.assembly == ASSEMBLY_OPTIONAL}

        assert set(resolve_package_profile("minimal")) == optional_ids == set(OPTIONAL_IDS)
        assert {"approval", "dataset"} <= set(resolve_package_profile("minimal"))

    def test_all_profile_items_are_shipped_optional_packages(self, shipped):
        optional_ids = {package.id for package in shipped if package.backend.assembly == ASSEMBLY_OPTIONAL}
        for name in list_package_profiles():
            assert set(resolve_package_profile(name)) <= optional_ids

    @pytest.mark.parametrize("name", ["bogus", "", "   ", "minimal2"])
    def test_unknown_profile_fails_fast_with_allowed_values(self, name):
        with pytest.raises(ImproperlyConfigured) as exc_info:
            resolve_package_profile(name)

        assert "PACKAGE_PROFILE=" in str(exc_info.value)
        assert "无效，可选值：full, standard, minimal" in str(exc_info.value)

    def test_profile_env_returns_both_csv_channels(self):
        assert profile_env("full") == {"PACKAGE_DISABLE": "", "VITE_PACKAGE_DISABLE": ""}
        assert profile_env("standard") == {
            "PACKAGE_DISABLE": "open_platform,integrations",
            "VITE_PACKAGE_DISABLE": "open_platform,integrations",
        }
        assert profile_env("minimal") == {
            "PACKAGE_DISABLE": "open_platform,integrations,message,dataset,ai,approval,plugin_market,ldap,ops_monitor,datamask",
            "VITE_PACKAGE_DISABLE": "open_platform,integrations,message,dataset,ai,approval,plugin_market,ldap,ops_monitor,datamask",
        }


class TestMergeWithExplicitDisable:
    def test_empty_profile_keeps_explicit_disable_unchanged(self):
        explicit = ["ai"]
        assert merge_package_disable("", explicit) is explicit
        assert merge_package_disable(None, explicit) is explicit
        assert merge_package_disable("   ", explicit) is explicit
        assert merge_package_disable("", None) == []

    def test_profile_and_explicit_are_merged_deduplicated_and_ordered(self):
        assert merge_package_disable("standard", ["integrations", "ai"]) == ["open_platform", "integrations", "ai"]
        assert merge_package_disable("standard", "integrations, ai") == ["open_platform", "integrations", "ai"]

    def test_unknown_profile_fails_fast(self):
        with pytest.raises(ImproperlyConfigured, match="PACKAGE_PROFILE='ghost' 无效"):
            merge_package_disable("ghost", ["ai"])

    def test_merged_profile_changes_shipped_assembly(self, shipped):
        disabled = merge_package_disable("standard", ["ai"])
        assembly = assemble_installed_apps(shipped, [], disabled_packages=disabled)

        assert assembly.disabled_package_ids == ("open_platform", "integrations", "ai")
        configs = set(assembly.core_app_configs)
        for package_id in ("open_platform", "integrations", "ai"):
            assert (
                f"{package_id}.apps.{''.join(part.capitalize() for part in package_id.split('_'))}Config" not in configs
            )

    def test_minimal_shipped_assembly_is_valid(self, shipped):
        assembly = assemble_installed_apps(shipped, [], disabled_packages=resolve_package_profile("minimal"))

        assert set(assembly.disabled_package_ids) == set(OPTIONAL_IDS)
        for package in shipped:
            if package.id in OPTIONAL_IDS:
                assert not set(package.backend.app_configs) & set(assembly.core_app_configs)


class TestValidateProfile:
    def test_all_profiles_validate_against_shipped_manifests(self, shipped):
        for name in list_package_profiles():
            assert validate_package_profile(name, shipped) == resolve_package_profile(name)

    def test_missing_optional_packages_are_reported_as_unknown(self):
        manifests = (_manifest("audit", ASSEMBLY_CORE),)

        with pytest.raises(ImproperlyConfigured, match="含未知官方包：open_platform、integrations；可摘除的包：无"):
            validate_package_profile("standard", manifests)

    def test_core_package_requires_disabled_package_fails_same_as_package_disable(self):
        manifests = (
            _manifest("audit", ASSEMBLY_CORE, requires=("open_platform",)),
            _manifest("open_platform", ASSEMBLY_OPTIONAL, order=5),
            _manifest("integrations", ASSEMBLY_OPTIONAL, order=6),
        )

        with pytest.raises(ImproperlyConfigured) as exc_info:
            validate_package_profile("standard", manifests)

        assert str(exc_info.value) == (
            "PACKAGE_DISABLE 摘除的包 open_platform 被已装配包 audit 依赖（清单 requires）；"
            "核心段依赖方 audit 不可摘除，或保留 open_platform"
        )
        assert validate_package_profile("full", manifests) == ()

    def test_requires_with_version_specifier_is_rejected(self):
        manifests = (
            _manifest("audit", ASSEMBLY_CORE, requires=("open_platform>=1.0",)),
            _manifest("open_platform", ASSEMBLY_OPTIONAL, order=5),
            _manifest("integrations", ASSEMBLY_OPTIONAL, order=6),
        )

        with pytest.raises(ImproperlyConfigured, match="PACKAGE_DISABLE 摘除的包 open_platform 被已装配包 audit 依赖"):
            validate_package_profile("standard", manifests)


class TestSettingsAndAvailability:
    def test_config_default_and_settings_forward(self):
        assert Config.defaults["PACKAGE_PROFILE"] == ""
        assert settings_base.PACKAGE_PROFILE == CONFIG.PACKAGE_PROFILE
        assert settings_base.PACKAGE_DISABLE == CONFIG.PACKAGE_DISABLE

    def test_kernel_contract_registers_profile_key(self):
        assert KERNEL_SETTINGS["PACKAGE_PROFILE"].default == ""
        assert "PACKAGE_PROFILE" in KERNEL_SETTINGS["PACKAGE_DISABLE"].purpose

    def test_availability_expands_profile_and_explicit_union(self):
        from common.core.package import availability

        with override_settings(PACKAGE_PROFILE="standard", PACKAGE_DISABLE=["ai"]):
            assert availability.disabled_package_ids() == frozenset({"open_platform", "integrations", "ai"})
            assert availability.is_package_enabled("open_platform") is False
            assert availability.is_package_enabled("message") is True

    def test_build_installed_apps_honors_merged_profile(self, monkeypatch):
        monkeypatch.setattr(apps_module, "CONFIG", SimpleNamespace(DEBUG=False, DEBUG_DEV=False))
        monkeypatch.setattr(apps_module, "PROJECT_DIR", str(REPO_ROOT))
        monkeypatch.delenv(apps_module.AUTO_DEMO_SEED_ENV, raising=False)
        monkeypatch.delenv(apps_module.AUTO_DAPHNE_ENV, raising=False)
        merged = merge_package_disable("minimal", [])

        apps = apps_module.build_installed_apps([], merged)

        for package_id in OPTIONAL_IDS:
            assert f"{package_id}.apps.{''.join(part.capitalize() for part in package_id.split('_'))}Config" not in apps

    @staticmethod
    def _settings_env(**extra):
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"PACKAGE_PROFILE", "PACKAGE_DISABLE", "XADMIN_CONFIG_OVERRIDES"}
        }
        env["DJANGO_SETTINGS_MODULE"] = "tests.settings_real"
        # 不装配 demo：demo_seed 条件装配 requires 全部可摘包，会与 profile 摘包冲突
        env["XADMIN_TEST_XADMIN_APPS"] = ""
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def test_settings_import_expands_profile_and_merges_explicit_disable(self):
        script = (
            "import json\n"
            "from django.conf import settings\n"
            "print(json.dumps({'profile': settings.PACKAGE_PROFILE, "
            "'disable': list(settings.PACKAGE_DISABLE)}, ensure_ascii=False))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            env=self._settings_env(PACKAGE_PROFILE="standard", PACKAGE_DISABLE="ai,message"),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert payload == {
            "profile": "standard",
            "disable": ["open_platform", "integrations", "ai", "message"],
        }

    def test_settings_import_fails_fast_on_unknown_profile(self):
        proc = subprocess.run(
            [sys.executable, "-c", "import server.settings"],
            cwd=REPO_ROOT,
            env=self._settings_env(PACKAGE_PROFILE="bogus"),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

        assert proc.returncode != 0
        assert "ImproperlyConfigured" in proc.stderr
        assert "PACKAGE_PROFILE='bogus' 无效，可选值：full, standard, minimal" in proc.stderr


class TestInstallerProfileParity:
    def test_installer_mapping_and_frontend_hint_match_server_profiles(self):
        if not INSTALLER_CONFIG_SH.is_file():
            pytest.skip("未检出 xadmin-installer，跳过安装器 profile 映射核对")

        text = INSTALLER_CONFIG_SH.read_text(encoding="utf-8")
        block = re.search(r"function package_profile_disabled\(\) \{(.*?)\n\}", text, re.S)
        assert block is not None, "config.sh 缺少 package_profile_disabled 函数"
        pairs = re.findall(r"\n\s*([a-z]+)\)\s*\n\s*echo \"([^\"]*)\"", block.group(1))
        installer_mapping = {name: value for name, value in pairs}

        assert installer_mapping == {name: ",".join(ids) for name, ids in PACKAGE_PROFILES.items()}
        for name, ids in PACKAGE_PROFILES.items():
            proc = subprocess.run(
                ["bash", "-c", f'{block.group(0)}\nprintf "%s" "$(package_profile_disabled {name})"'],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, proc.stderr
            assert proc.stdout == ",".join(ids)
        unknown = subprocess.run(
            ["bash", "-c", f"{block.group(0)}\npackage_profile_disabled bogus"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert unknown.returncode != 0
        assert 'package_profile_disabled "${value}"' in text
        assert "PACKAGE_DISABLE=${disabled}" in text
        assert "VITE_PACKAGE_DISABLE=${disabled}" in text
        assert "--build-arg VITE_PACKAGE_DISABLE=${disabled}" in text
        if INSTALLER_CONFIG_EXAMPLE.is_file():
            assert re.search(r"(?m)^PACKAGE_PROFILE=", INSTALLER_CONFIG_EXAMPLE.read_text(encoding="utf-8"))
