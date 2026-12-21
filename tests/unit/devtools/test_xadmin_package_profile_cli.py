# -*- coding: utf-8 -*-
"""``xadmin package profile list/show`` 单测：JSON 形状、人类输出、退出码与校验失败。"""

import io
import json

from django.core.management import call_command

from common.core.package import (
    ASSEMBLY_CORE,
    ASSEMBLY_OPTIONAL,
    BackendDeclaration,
    PackageManifest,
    PackageManifestError,
)
from devtools.services.xadmin_cli import package_profile as cli_profile

PROFILE_KEYS = {"name", "disabled", "env", "ok", "problems"}


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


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


def test_profile_list_json_real_host():
    code, stdout, stderr = _run("package", "profile", "list", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "count", "profiles", "problems"}
    assert payload["ok"] is True
    assert payload["count"] == len(payload["profiles"]) == 3
    assert payload["problems"] == []
    by_name = {item["name"]: item for item in payload["profiles"]}
    assert list(by_name) == ["full", "standard", "minimal"]
    assert all(set(item) == PROFILE_KEYS for item in payload["profiles"])
    assert by_name["full"]["disabled"] == []
    assert by_name["full"]["env"] == {"PACKAGE_DISABLE": "", "VITE_PACKAGE_DISABLE": ""}
    assert by_name["standard"]["disabled"] == ["open_platform", "integrations"]
    assert by_name["standard"]["env"]["VITE_PACKAGE_DISABLE"] == "open_platform,integrations"
    assert by_name["minimal"]["disabled"] == [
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
    ]
    assert all(item["ok"] is True for item in payload["profiles"])


def test_profile_show_json_and_human_output():
    code, stdout, stderr = _run("package", "profile", "show", "standard", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "profile", "problems"}
    assert payload["ok"] is True
    assert payload["problems"] == []
    profile = payload["profile"]
    assert set(profile) == PROFILE_KEYS
    assert profile["name"] == "standard"
    assert profile["disabled"] == ["open_platform", "integrations"]
    assert profile["env"] == {
        "PACKAGE_DISABLE": "open_platform,integrations",
        "VITE_PACKAGE_DISABLE": "open_platform,integrations",
    }

    code, stdout, stderr = _run("package", "profile", "show", "minimal")
    assert code == 0, stderr
    assert "[xadmin package profile show] minimal" in stdout
    assert (
        "PACKAGE_DISABLE=open_platform,integrations,message,dataset,ai,approval,plugin_market,ldap,ops_monitor,datamask"
        in stdout
    )
    assert (
        "VITE_PACKAGE_DISABLE=open_platform,integrations,message,dataset,ai,approval,plugin_market,ldap,ops_monitor,datamask"
        in stdout
    )
    assert "校验：通过" in stdout


def test_profile_list_human_table():
    code, stdout, stderr = _run("package", "profile", "list")

    assert code == 0, stderr
    assert "[xadmin package profile list] 共 3 个 profile" in stdout
    for column in ("PROFILE", "禁用包", "PACKAGE_DISABLE", "VITE_PACKAGE_DISABLE", "校验"):
        assert column in stdout
    assert "open_platform,integrations" in stdout


def test_profile_show_unknown_name_json_and_human():
    code, stdout, stderr = _run("package", "profile", "show", "ghost", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["profile"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-103"
    assert "PACKAGE_PROFILE='ghost' 无效，可选值：full, standard, minimal" in payload["problems"][0]["message"]
    assert "XADM-PKG-103" in stderr

    code, stdout, stderr = _run("package", "profile", "show", "ghost")
    assert code == 1
    assert stdout == ""
    assert "XADM-PKG-103" in stderr


def test_profile_show_validation_failure_reports_assembly_problem(monkeypatch):
    manifests = (
        _manifest("audit", ASSEMBLY_CORE, requires=("open_platform",)),
        _manifest("open_platform", ASSEMBLY_OPTIONAL, order=5),
        _manifest("integrations", ASSEMBLY_OPTIONAL, order=6),
    )
    monkeypatch.setattr(cli_profile, "load_official_packages", lambda _project: manifests)

    code, stdout, stderr = _run("package", "profile", "show", "standard", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["profile"]["ok"] is False
    assert payload["profile"]["env"]["PACKAGE_DISABLE"] == "open_platform,integrations"
    assert payload["problems"][0]["code"] == "XADM-PKG-103"
    assert "PACKAGE_DISABLE 摘除的包 open_platform 被已装配包 audit 依赖" in payload["problems"][0]["message"]
    assert "XADM-PKG-103" in stderr


def test_profile_list_manifest_failure_keeps_mapping_and_reports_problem(monkeypatch):
    def _raise(_project):
        raise PackageManifestError("未发现官方包清单", "XADM-PKG-101")

    monkeypatch.setattr(cli_profile, "load_official_packages", _raise)

    code, stdout, stderr = _run("package", "profile", "list", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["count"] == 3
    assert len(payload["problems"]) == 1
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert payload["problems"][0]["message"] == "未发现官方包清单"
    assert (
        payload["profiles"][2]["env"]["PACKAGE_DISABLE"]
        == "open_platform,integrations,message,dataset,ai,approval,plugin_market,ldap,ops_monitor,datamask"
    )
    assert all(item["ok"] is False for item in payload["profiles"])
    assert "XADM-PKG-101" in stderr


def test_profile_command_unknown_action():
    result = cli_profile.run_profile_command({"profile_action": "bogus"})

    assert result.exit_code == 2
    assert result.payload["problems"][0]["code"] == "XADM-PKG-001"
