# -*- coding: utf-8 -*-
"""内置包目录守护：统一内置 app 清单与 INSTALLED_APPS 装配快照。"""

from types import SimpleNamespace

import pytest

from common.core.package import (
    BUILTIN_APP_LABELS,
    BUILTIN_APP_SPECS,
    BUILTIN_CORE_APP_CONFIGS,
    LEGACY_BUILTIN_APPS,
    builtin_app_config,
)
from server.settings import apps as apps_module

EXPECTED_CORE_APP_CONFIGS = (
    "identity.apps.IdentityConfig",
    "file.apps.FileConfig",
    "audit.apps.AuditConfig",
    "task.apps.TaskConfig",
    "system.apps.SystemConfig",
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
)

EXPECTED_INSTALLED_APPS = (
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    *EXPECTED_CORE_APP_CONFIGS,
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
    return stub


def test_builtin_catalog_has_17_unique_specs():
    assert len(BUILTIN_APP_SPECS) == 17
    assert len({spec.label for spec in BUILTIN_APP_SPECS}) == 17
    assert len({spec.app_config for spec in BUILTIN_APP_SPECS}) == 17
    assert BUILTIN_APP_LABELS == LEGACY_BUILTIN_APPS
    assert len(BUILTIN_APP_LABELS) == 17
    assert set(BUILTIN_APP_LABELS) == {spec.label for spec in BUILTIN_APP_SPECS}
    for spec in BUILTIN_APP_SPECS:
        assert spec.app_config.startswith(f"{spec.label}.apps."), spec


def test_core_catalog_matches_assembly_order():
    core_specs = [spec for spec in BUILTIN_APP_SPECS if spec.core_assembly]
    assert len(core_specs) == 15
    assert BUILTIN_CORE_APP_CONFIGS == EXPECTED_CORE_APP_CONFIGS
    non_core = {spec.label: spec.app_config for spec in BUILTIN_APP_SPECS if not spec.core_assembly}
    assert non_core == {
        "demo": "demo.apps.DemoConfig",
        "demo_seed": "demo_seed.apps.DemoSeedConfig",
    }
    assert builtin_app_config("demo_seed") == "demo_seed.apps.DemoSeedConfig"
    with pytest.raises(KeyError):
        builtin_app_config("ghost_app")


def test_installed_apps_snapshot_without_optional_apps(config_stub):
    installed = apps_module.build_installed_apps([])

    assert tuple(installed) == EXPECTED_INSTALLED_APPS
    assert len(installed) == len(set(installed))
    core_start = installed.index("django.contrib.staticfiles") + 1
    assert tuple(installed[core_start : core_start + 15]) == BUILTIN_CORE_APP_CONFIGS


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
    assert xadmin_apps[0] in installed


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


def test_builtin_package_registry_validates_without_problems():
    from common.core.package import discover_package_records, validate_package_registry

    records = discover_package_records()

    assert len(records) == len(BUILTIN_APP_SPECS) == 17
    assert {spec.label for spec in BUILTIN_APP_SPECS} <= {record.manifest.id for record in records}
    assert validate_package_registry(records) == []


def test_xadmin_package_validate_cli_reports_17_packages_ok():
    import io
    import json

    from django.core.management import call_command

    out, err = io.StringIO(), io.StringIO()
    call_command("xadmin", "package", "validate", "--json", stdout=out, stderr=err)

    payload = json.loads(out.getvalue())
    assert payload == {"ok": True, "checked": 17, "problems": []}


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
