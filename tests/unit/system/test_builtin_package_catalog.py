# -*- coding: utf-8 -*-
"""官方包清单守护：22 个内置 app 的清单元数据与 INSTALLED_APPS 装配快照。"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from common.core.package import (
    ASSEMBLY_CORE,
    ASSEMBLY_DEMO_SEED,
    ASSEMBLY_OPTIONAL,
    ASSEMBLY_XADMIN_APPS,
    discover_package_records,
    load_official_packages,
    official_manifest_files,
    validate_package_registry,
)
from server.settings import apps as apps_module

REPO_ROOT = Path(__file__).resolve().parents[3]
OFFICIAL_PACKAGES = load_official_packages(REPO_ROOT)
OFFICIAL_LABELS = tuple(sorted(package.id for package in OFFICIAL_PACKAGES))
CORE_PACKAGES = sorted(
    (package for package in OFFICIAL_PACKAGES if package.backend.assembly == ASSEMBLY_CORE),
    key=lambda package: (package.backend.order, package.id),
)
CORE_APP_CONFIGS = tuple(config for package in CORE_PACKAGES for config in package.backend.app_configs)


def _class_name(package_id):
    return "".join(part.capitalize() for part in package_id.split("_"))


EXPECTED_CORE_APP_CONFIGS = (
    "identity.apps.IdentityConfig",
    "file.apps.FileConfig",
    "audit.apps.AuditConfig",
    "task.apps.TaskConfig",
    "system.apps.SystemConfig",
    "settings.apps.SettingsConfig",
    "mfa.apps.MfaConfig",
    "notifications.apps.NotificationsConfig",
    "captcha.apps.CaptchaConfig",
    "devtools.apps.DevtoolsConfig",
)

# 默认核心段 = 常驻包（core）+ 默认装入的可摘包（optional，与 core 同段按 (order, id) 排序）；
# 默认配置不摘除任何包，所以默认 INSTALLED_APPS 快照仍含 7 个 optional 包
EXPECTED_DEFAULT_CORE_APP_CONFIGS = (
    "identity.apps.IdentityConfig",
    "file.apps.FileConfig",
    "audit.apps.AuditConfig",
    "task.apps.TaskConfig",
    "open_platform.apps.OpenPlatformConfig",
    "system.apps.SystemConfig",
    "plugin_market.apps.PluginMarketConfig",
    "approval.apps.ApprovalConfig",
    "ai.apps.AiConfig",
    "dataset.apps.DatasetConfig",
    "settings.apps.SettingsConfig",
    "mfa.apps.MfaConfig",
    "notifications.apps.NotificationsConfig",
    "captcha.apps.CaptchaConfig",
    "message.apps.MessageConfig",
    "integrations.apps.IntegrationsConfig",
    "devtools.apps.DevtoolsConfig",
    "ldap.apps.LdapConfig",
    "ops_monitor.apps.OpsConfig",
    "datamask.apps.DatamaskConfig",
)

EXPECTED_INSTALLED_APPS = (
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    *EXPECTED_DEFAULT_CORE_APP_CONFIGS,
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "rest_framework",
    "django_filters",
    "django_celery_results",
    "django_celery_beat",
    "imagekit",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "common.apps.CommonConfig",
    "django.contrib.postgres",
)


@pytest.fixture
def config_stub(monkeypatch):
    """隔离本机 config.yml 的 DEBUG 状态，默认非调试且非 DEBUG_DEV。"""

    stub = SimpleNamespace(DEBUG=False, DEBUG_DEV=False)
    monkeypatch.setattr(apps_module, "CONFIG", stub)
    monkeypatch.delenv(apps_module.AUTO_DEMO_SEED_ENV, raising=False)
    monkeypatch.delenv(apps_module.AUTO_DAPHNE_ENV, raising=False)
    return stub


def test_official_manifest_files_cover_22_packages():
    manifest_files = official_manifest_files(REPO_ROOT)
    assert len(manifest_files) == 22
    assert {path.parent.name for path in manifest_files} == set(OFFICIAL_LABELS)


def test_official_manifests_have_22_unique_apps():
    assert len(OFFICIAL_PACKAGES) == 22
    assert len({package.id for package in OFFICIAL_PACKAGES}) == 22
    assert len(OFFICIAL_LABELS) == 22
    configs = [config for package in OFFICIAL_PACKAGES for config in package.backend.app_configs]
    assert len(configs) == len(set(configs)) == 22
    app_config_names = {"ops_monitor": "ops_monitor.apps.OpsConfig"}
    for package in OFFICIAL_PACKAGES:
        assert package.backend.apps == (package.id,)
        expected = app_config_names.get(package.id, f"{package.id}.apps.{_class_name(package.id)}Config")
        assert package.backend.app_configs == (expected,)


def test_core_catalog_matches_assembly_order():
    assert len(CORE_PACKAGES) == 10
    assert CORE_APP_CONFIGS == EXPECTED_CORE_APP_CONFIGS
    non_core = {
        package.id: package.backend.app_configs[0]
        for package in OFFICIAL_PACKAGES
        if package.backend.assembly != ASSEMBLY_CORE
    }
    assert non_core == {
        "ai": "ai.apps.AiConfig",
        "approval": "approval.apps.ApprovalConfig",
        "dataset": "dataset.apps.DatasetConfig",
        "integrations": "integrations.apps.IntegrationsConfig",
        "message": "message.apps.MessageConfig",
        "open_platform": "open_platform.apps.OpenPlatformConfig",
        "plugin_market": "plugin_market.apps.PluginMarketConfig",
        "ldap": "ldap.apps.LdapConfig",
        "ops_monitor": "ops_monitor.apps.OpsConfig",
        "datamask": "datamask.apps.DatamaskConfig",
        "demo": "demo.apps.DemoConfig",
        "demo_seed": "demo_seed.apps.DemoSeedConfig",
    }
    assemblies = {
        package.id: package.backend.assembly
        for package in OFFICIAL_PACKAGES
        if package.backend.assembly != ASSEMBLY_CORE
    }
    assert assemblies == {
        "ai": ASSEMBLY_OPTIONAL,
        "approval": ASSEMBLY_OPTIONAL,
        "dataset": ASSEMBLY_OPTIONAL,
        "integrations": ASSEMBLY_OPTIONAL,
        "message": ASSEMBLY_OPTIONAL,
        "open_platform": ASSEMBLY_OPTIONAL,
        "plugin_market": ASSEMBLY_OPTIONAL,
        "ldap": ASSEMBLY_OPTIONAL,
        "ops_monitor": ASSEMBLY_OPTIONAL,
        "datamask": ASSEMBLY_OPTIONAL,
        "demo": ASSEMBLY_XADMIN_APPS,
        "demo_seed": ASSEMBLY_DEMO_SEED,
    }


def test_default_core_segment_adds_optional_packages_in_order():
    default_core = sorted(
        (package for package in OFFICIAL_PACKAGES if package.backend.assembly in (ASSEMBLY_CORE, ASSEMBLY_OPTIONAL)),
        key=lambda package: (package.backend.order, package.id),
    )

    assert tuple(config for package in default_core for config in package.backend.app_configs) == (
        EXPECTED_DEFAULT_CORE_APP_CONFIGS
    )


def test_installed_apps_snapshot_without_optional_apps(config_stub):
    installed = apps_module.build_installed_apps([])

    assert tuple(installed) == EXPECTED_INSTALLED_APPS
    assert len(installed) == len(set(installed))
    core_start = installed.index("django.contrib.staticfiles") + 1
    segment = tuple(installed[core_start : core_start + len(EXPECTED_DEFAULT_CORE_APP_CONFIGS)])
    assert segment == EXPECTED_DEFAULT_CORE_APP_CONFIGS


def test_xadmin_apps_appended_before_common(config_stub):
    installed = apps_module.build_installed_apps(["my_ext"])

    assert installed.index("my_ext") == installed.index("common.apps.CommonConfig") - 1
    assert installed[-1] == "django.contrib.postgres"
    assert "demo_seed.apps.DemoSeedConfig" not in installed
    assert "daphne" not in installed
    without_ext = [item for item in installed if item != "my_ext"]
    assert tuple(without_ext) == EXPECTED_INSTALLED_APPS
    assert len(installed) == len(set(installed))


@pytest.mark.parametrize("xadmin_apps", [["demo"], ["demo.apps.DemoConfig"]])
def test_demo_seed_registered_for_demo_app_without_debug(config_stub, xadmin_apps):
    installed = apps_module.build_installed_apps(xadmin_apps)

    assert installed.index("demo_seed.apps.DemoSeedConfig") == installed.index("common.apps.CommonConfig") - 1
    assert installed[0] != "daphne"
    assert "demo.apps.DemoConfig" in installed
    assert installed.index("demo.apps.DemoConfig") == installed.index("demo_seed.apps.DemoSeedConfig") - 1


def test_debug_and_debug_dev_enable_demo_seed_and_daphne(config_stub):
    config_stub.DEBUG = True
    installed = apps_module.build_installed_apps([])

    assert installed[0] == "daphne"
    assert installed.index("demo_seed.apps.DemoSeedConfig") == installed.index("common.apps.CommonConfig") - 1
    assert installed[-1] == "django.contrib.postgres"

    config_stub.DEBUG = False
    config_stub.DEBUG_DEV = True
    debug_dev_installed = apps_module.build_installed_apps([])

    assert debug_dev_installed[0] == "daphne"
    assert "demo_seed.apps.DemoSeedConfig" in debug_dev_installed


def test_official_package_registry_validates_without_problems():
    records = discover_package_records()

    assert len(records) == len(OFFICIAL_LABELS) == 22
    assert set(OFFICIAL_LABELS) <= {record.manifest.id for record in records}
    assert {record.source for record in records} == {"xadmin.json"}
    assert validate_package_registry(records) == []


def test_xadmin_package_validate_cli_reports_22_packages_ok():
    import io
    import json

    from django.core.management import call_command

    out, err = io.StringIO(), io.StringIO()
    call_command("xadmin", "package", "validate", "--json", stdout=out, stderr=err)

    payload = json.loads(out.getvalue())
    assert payload == {
        "ok": True,
        "checked": 22,
        "problems": [],
        "deep": False,
        "notice": "注册表模式不支持深度校验；请用 `xadmin package validate <路径> --deep`",
    }


def test_xadmin_package_validate_cli_reports_broken_22nd_manifest(monkeypatch, tmp_path):
    import io
    import json

    from django.core.management import call_command

    from common.core.package import PackageRecords, Problem
    from devtools.services.xadmin_cli import package as cli_package

    records = list(discover_package_records())
    assert len(records) == 22
    broken_path = str(tmp_path / "broken_22" / "xadmin.json")
    discovery_problems = [
        Problem(
            code="XADM-PKG-101",
            message=f"{broken_path} 不是合法 JSON",
            path=broken_path,
        )
    ]
    monkeypatch.setattr(
        cli_package,
        "discover_package_records",
        lambda: PackageRecords(records[:21], discovery_problems),
    )
    out, err = io.StringIO(), io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command("xadmin", "package", "validate", "--json", stdout=out, stderr=err)

    assert exc_info.value.code == 1
    payload = json.loads(out.getvalue())
    assert payload["ok"] is False
    assert payload["checked"] == 21
    assert any(problem["code"] == "XADM-PKG-101" and problem["path"] == broken_path for problem in payload["problems"])


def test_package_registry_summary_uses_current_host_and_sdk(monkeypatch):
    from common.plugin_sdk import PLUGIN_SDK_VERSION
    from system.utils.platform import package_doctor

    captured = {}

    def fake_validate(records, **kwargs):
        captured["records"] = records
        captured["kwargs"] = kwargs
        return []

    monkeypatch.setattr(package_doctor, "discover_package_records", lambda: ["p1", "p2", "p3"])
    monkeypatch.setattr(package_doctor, "validate_package_registry", fake_validate)

    count, problems = package_doctor.package_registry_summary()

    assert count == 3
    assert problems == []
    assert captured["records"] == ["p1", "p2", "p3"]
    assert captured["kwargs"]["sdk_backend_version"] == PLUGIN_SDK_VERSION
    assert captured["kwargs"].get("host_version", "") == ""


def test_package_registry_summary_includes_discovery_failures(monkeypatch):
    from common.core.package import PackageRecords, Problem
    from system.utils.platform import package_doctor

    failure = Problem(code="XADM-PKG-101", message="broken manifest", path="/tmp/broken/xadmin.json")
    monkeypatch.setattr(package_doctor, "discover_package_records", lambda: PackageRecords([], [failure]))
    monkeypatch.setattr(package_doctor, "validate_package_registry", lambda records, **kwargs: [])

    count, problems = package_doctor.package_registry_summary()

    assert count == 0
    assert problems == [failure]


def test_report_package_registry_passes_when_clean(monkeypatch):
    from system.utils.platform import package_doctor
    from system.utils.platform.report_marks import PASS

    monkeypatch.setattr(package_doctor, "discover_package_records", lambda: [object()])
    monkeypatch.setattr(package_doctor, "validate_package_registry", lambda records, **kwargs: [])
    rows = []

    package_doctor.report_package_registry(lambda *args: rows.append(args))

    assert len(rows) == 1
    mark, name, detail = rows[0]
    assert mark == PASS
    assert name == "包注册表"
    assert "1 个包" in detail
    assert "问题 0 个" in detail


def test_report_package_registry_fails_and_lists_problem_codes(monkeypatch):
    from common.core.package import Problem
    from system.utils.platform import package_doctor
    from system.utils.platform.report_marks import FAIL

    monkeypatch.setattr(package_doctor, "discover_package_records", lambda: [object(), object()])
    problems = [
        Problem(code="XADM-PKG-206", message="host 不兼容", package="my_package"),
        Problem(code="XADM-PKG-201", message="package id 重复", package="my_package"),
        Problem(code="XADM-PKG-206", message="host 不兼容（另一条）", package="other"),
    ]
    monkeypatch.setattr(package_doctor, "validate_package_registry", lambda records, **kwargs: problems)
    rows = []

    package_doctor.report_package_registry(lambda *args: rows.append(args))

    mark, name, detail, fix = rows[0]
    assert mark == FAIL
    assert name == "包注册表"
    assert "2 个包" in detail
    assert "3 个问题" in detail
    assert "XADM-PKG-201" in detail
    assert "XADM-PKG-206" in detail
    assert "xadmin package validate" in fix


@pytest.mark.parametrize(("attr", "value"), [("DEBUG", True), ("DEBUG_DEV", True)])
def test_auto_demo_seed_switch_disables_debug_implicit_but_keeps_explicit_demo(config_stub, monkeypatch, attr, value):
    setattr(config_stub, attr, value)
    monkeypatch.setenv(apps_module.AUTO_DEMO_SEED_ENV, "0")
    implicit = apps_module.build_installed_apps([])
    assert "demo_seed.apps.DemoSeedConfig" not in implicit
    explicit = apps_module.build_installed_apps(["demo"])
    assert "demo_seed.apps.DemoSeedConfig" in explicit


@pytest.mark.parametrize("raw", ["0", "false", "NO", "off"])
def test_auto_daphne_switch_disables_debug_insert(config_stub, monkeypatch, raw):
    config_stub.DEBUG = True
    monkeypatch.setenv(apps_module.AUTO_DAPHNE_ENV, raw)
    installed = apps_module.build_installed_apps([])
    assert "daphne" not in installed
    assert "demo_seed.apps.DemoSeedConfig" in installed
