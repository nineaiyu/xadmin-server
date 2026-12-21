# -*- coding: utf-8 -*-
"""统一插件 CLI（xadmin package list/show/validate）单测：JSON 协议、退出码与写盘行为。"""

import io
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from common.core.package import (
    BackendDeclaration,
    ModuleDeclaration,
    PackageManifest,
    PackageRecord,
    Problem,
    RuntimeDeclaration,
)
from devtools.services.xadmin_cli import package as cli_package

VALID_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-demo",
    "name": "Acme Demo",
    "version": "0.1.0",
    "kind": "third-party",
    "backend": {"apps": ["acme_demo"]},
}


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _make_record(
    package_id,
    *,
    kind="third-party",
    source="xadmin.json",
    apps=None,
    modules=(),
    requires=(),
    host="",
    version="0.1.0",
    entry="",
    manifest_path="",
    registered=True,
    runtime=None,
):
    manifest = PackageManifest(
        id=package_id,
        name=f"{package_id} 名称",
        version=version,
        kind=kind,
        host=host,
        requires=tuple(requires),
        modules=tuple(modules),
        backend=BackendDeclaration(apps=tuple(apps) if apps is not None else (package_id.replace("-", "_"),)),
        seeds=("seeds",),
        runtime=runtime or RuntimeDeclaration(),
    )
    return PackageRecord(
        manifest=manifest,
        source=source,
        entry=entry or package_id,
        manifest_path=manifest_path,
        registered=registered,
    )


def _patch_registry(monkeypatch, records, problems=None):
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: list(records))

    def fake_validate(items, host_version="", sdk_backend_version=""):
        return list(problems or [])

    monkeypatch.setattr(cli_package, "validate_package_registry", fake_validate)


def _write_manifest(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------- list


def test_list_json_real_discovery_smoke():
    code, stdout, _stderr = _run("package", "list", "--json")

    payload = json.loads(stdout)
    assert payload["count"] == len(payload["packages"]) > 0
    assert isinstance(payload["ok"], bool)
    assert code == (0 if payload["ok"] else 1)
    ids = {item["id"] for item in payload["packages"]}
    assert "identity" in ids or "system" in ids
    sample = payload["packages"][0]
    expected_keys = {
        "id",
        "name",
        "version",
        "kind",
        "description",
        "host",
        "sdk",
        "apps",
        "modules",
        "frontend",
        "source",
        "entry",
        "manifest_path",
        "registered",
    }
    assert expected_keys <= set(sample)
    assert set(sample["sdk"]) == {"backend", "frontend"}
    if sample["modules"]:
        assert {"id", "name", "level", "depends", "owner", "frontend"} <= set(sample["modules"][0])


def test_list_json_kind_and_source_filters(monkeypatch):
    records = [
        _make_record("acme-official", kind="official", source="xadmin.json"),
        _make_record("acme-third", kind="third-party", source="xadmin.json"),
        _make_record("identity", kind="official", source="xadmin.json"),
    ]
    _patch_registry(monkeypatch, records)

    code, stdout, _stderr = _run("package", "list", "--json", "--kind", "official")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["count"] == 2
    assert {item["id"] for item in payload["packages"]} == {"acme-official", "identity"}

    code, stdout, _stderr = _run("package", "list", "--json", "--source", "xadmin.json")
    payload = json.loads(stdout)
    assert code == 0
    assert {item["id"] for item in payload["packages"]} == {"acme-official", "acme-third", "identity"}

    code, stdout, _stderr = _run("package", "list", "--json", "--kind", "official", "--source", "xadmin.json")
    payload = json.loads(stdout)
    assert {item["id"] for item in payload["packages"]} == {"acme-official", "identity"}


def test_list_problems_make_ok_false_and_exit_one(monkeypatch):
    records = [_make_record("acme-official", kind="official", source="xadmin.json")]
    problems = [
        Problem(code="XADM-PKG-206", message="宿主版本不兼容", package="acme-official", path="/tmp/acme/xadmin.json"),
        Problem(code="XADM-PKG-204", message="模块依赖缺失", package="acme-official", module="acme_mod"),
    ]
    _patch_registry(monkeypatch, records, problems=problems)

    code, stdout, stderr = _run("package", "list", "--json", "--kind", "third-party")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["count"] == 0
    assert payload["packages"] == []
    assert payload["problems"][0] == {
        "code": "XADM-PKG-206",
        "message": "宿主版本不兼容",
        "package": "acme-official",
        "path": "/tmp/acme/xadmin.json",
    }
    assert "module" not in payload["problems"][0]
    assert payload["problems"][1] == {
        "code": "XADM-PKG-204",
        "message": "模块依赖缺失",
        "package": "acme-official",
        "module": "acme_mod",
    }
    assert "path" not in payload["problems"][1]
    assert "XADM-PKG-206" in stderr


def test_list_human_table_and_empty_hint(monkeypatch):
    records = [
        _make_record("acme-official", kind="official", source="xadmin.json", modules=(ModuleDeclaration(id="m1"),)),
        _make_record("acme-third", kind="third-party", source="xadmin.json", registered=False),
    ]
    _patch_registry(monkeypatch, records)

    code, stdout, _stderr = _run("package", "list")

    assert code == 0
    for column in ("ID", "名称", "版本", "类型", "来源", "APPS", "模块数", "已注册"):
        assert column in stdout
    official_line = next(line for line in stdout.splitlines() if "acme-official" in line)
    assert "official" in official_line
    assert "xadmin.json" in official_line
    assert "是" in official_line
    third_line = next(line for line in stdout.splitlines() if "acme-third" in line)
    assert "否" in third_line

    _patch_registry(monkeypatch, [])
    code, stdout, _stderr = _run("package", "list")
    assert code == 0
    assert "未发现" in stdout
    assert "adopt" not in stdout


# ---------------------------------------------------------------- show


def test_show_json_success(monkeypatch):
    module = ModuleDeclaration(id="acme_crm", name="CRM", level="optional", owner="acme_crm")
    record = _make_record(
        "acme-crm",
        modules=(module,),
        entry="acme_crm",
        manifest_path="/tmp/acme_crm/xadmin.json",
    )
    _patch_registry(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "show", "acme-crm", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package"]["id"] == "acme-crm"
    assert payload["package"]["manifest_path"] == "/tmp/acme_crm/xadmin.json"
    assert payload["modules"] == [
        {
            "id": "acme_crm",
            "name": "CRM",
            "level": "optional",
            "depends": [],
            "owner": "acme_crm",
            "frontend": {"views": [], "api": [], "i18n": []},
        }
    ]
    assert payload["problems"] == []


def test_show_not_found_json_and_human(monkeypatch):
    _patch_registry(monkeypatch, [])

    code, stdout, stderr = _run("package", "show", "ghost-pkg", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package"] is None
    assert len(payload["problems"]) == 1
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert payload["problems"][0]["package"] == "ghost-pkg"
    assert "XADM-PKG-301" in stderr

    code, stdout, stderr = _run("package", "show", "ghost-pkg")
    assert code == 1
    assert stdout == ""
    assert "XADM-PKG-301" in stderr


def test_show_human_summary_and_module_table(monkeypatch):
    module = ModuleDeclaration(id="acme_crm", name="CRM", level="optional", owner="acme_crm")
    record = _make_record("acme-crm", modules=(module,), manifest_path="/tmp/acme_crm/xadmin.json")
    _patch_registry(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "show", "acme-crm")

    assert code == 0
    assert "acme-crm" in stdout
    assert "0.1.0" in stdout
    assert "前端：-（bundled）" in stdout
    assert "模块ID" in stdout
    assert "acme_crm" in stdout
    assert "CRM" in stdout


def test_show_exposes_runtime_declaration_json_and_human(monkeypatch):
    record = _make_record(
        "acme-runtime",
        apps=(),
        runtime=RuntimeDeclaration(capabilities=("routes", "storage")),
    )
    _patch_registry(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "show", "acme-runtime", "--json")
    assert code == 0
    assert json.loads(stdout)["package"]["runtime"] == {
        "capabilities": ["routes", "storage"],
        "requiresRestart": False,
    }

    code, stdout, _stderr = _run("package", "show", "acme-runtime")
    assert code == 0
    assert "运行时能力：routes,storage" in stdout
    assert "需重启：否" in stdout

    dual = _make_record("acme-dual", apps=("acme_dual_app",))
    _patch_registry(monkeypatch, [dual])
    code, stdout, _stderr = _run("package", "show", "acme-dual", "--json")
    assert code == 0
    assert json.loads(stdout)["package"]["runtime"] == {"capabilities": [], "requiresRestart": True}
    code, stdout, _stderr = _run("package", "show", "acme-dual")
    assert code == 0
    assert "运行时能力：-" in stdout
    assert "需重启：是" in stdout


def test_show_json_includes_settings_schema_summary(tmp_path, monkeypatch):
    (tmp_path / "settings.schema.json").write_text(
        json.dumps({"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "default": "x"}]}),
        encoding="utf-8",
    )
    manifest = PackageManifest(
        id="acme-crm",
        name="Acme CRM",
        version="0.1.0",
        kind="third-party",
        backend=BackendDeclaration(apps=("acme_crm",), settings_schema="settings.schema.json"),
        root=tmp_path,
    )
    record = PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry="acme_crm",
        manifest_path=str(tmp_path / "xadmin.json"),
    )
    _patch_registry(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "show", "acme-crm", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["settings_schema"]["path"] == "settings.schema.json"
    assert payload["settings_schema"]["count"] == 1
    assert payload["settings_schema"]["entries"][0]["key"] == "DEMO_KEY"

    code, stdout, _stderr = _run("package", "show", "acme-crm")
    assert code == 0
    assert "配置Schema：settings.schema.json（1 项）" in stdout


# ---------------------------------------------------------------- settings


def test_settings_json_lists_official_schema_packages():
    code, stdout, _stderr = _run("package", "settings", "--json")

    payload = json.loads(stdout)
    assert code == 0
    assert payload["ok"] is True
    assert payload["count"] == 9
    assert payload["problems"] == []
    assert payload["diagnostics"]["ok"] is True
    assert payload["diagnostics"]["conflicts"] == []
    ids = {item["package_id"] for item in payload["packages"]}
    assert ids == {"audit", "file", "identity", "settings", "system", "task", "approval", "message", "ops_monitor"}
    file_item = next(item for item in payload["packages"] if item["package_id"] == "file")
    assert file_item["settings_schema"]["count"] == 22


def test_settings_single_package_json_and_human(monkeypatch):
    code, stdout, _stderr = _run("package", "settings", "identity", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "identity"
    assert payload["settings_schema"]["count"] == 11
    assert payload["diagnostics"]["ok"] is True
    assert payload["problems"] == []

    code, stdout, _stderr = _run("package", "settings", "identity")
    assert code == 0
    assert "配置Schema：settings.schema.json（11 项）" in stdout
    assert "KEY" in stdout
    assert "SCIM_TOKEN" in stdout


def test_settings_not_found_returns_301():
    code, stdout, stderr = _run("package", "settings", "ghost-pkg", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package_id"] == "ghost-pkg"
    assert payload["settings_schema"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr


def test_settings_reports_dotted_alias_mapping_and_conflicts(tmp_path, monkeypatch):
    (tmp_path / "settings.schema.json").write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "key": "acme.crm.token",
                        "type": "string",
                        "default": "",
                        "secret": True,
                        "configKey": "ACME_LEGACY_TOKEN",
                    }
                ],
            },
        ),
        encoding="utf-8",
    )
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    (seeds / "manifest.json").write_text(
        json.dumps({"version": 1, "app": "acme_crm", "config_keys": ["ACME_LEGACY_TOKEN"]}),
        encoding="utf-8",
    )
    manifest = PackageManifest(
        id="acme-crm",
        name="Acme CRM",
        version="0.1.0",
        kind="third-party",
        backend=BackendDeclaration(
            apps=("acme_crm",),
            settings_schema="settings.schema.json",
        ),
        seeds=("seeds",),
        root=tmp_path,
    )
    record = PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry="acme_crm",
        manifest_path=str(tmp_path / "xadmin.json"),
    )
    _patch_registry(monkeypatch, [record])

    code, stdout, _stderr = _run("package", "settings", "acme-crm", "--json")
    payload = json.loads(stdout)
    assert code == 0
    assert payload["ok"] is True
    assert payload["diagnostics"]["mappings"] == [
        {
            "package": "acme-crm",
            "key": "acme.crm.token",
            "configKey": "ACME_LEGACY_TOKEN",
            "storageKey": "ACME_LEGACY_TOKEN",
        }
    ]
    assert payload["settings_schema"]["entries"][0]["configKey"] == "ACME_LEGACY_TOKEN"


# ---------------------------------------------------------------- validate


def test_validate_single_manifest_ok_and_host_override(tmp_path):
    path = _write_manifest(tmp_path / "xadmin.json", {**VALID_MANIFEST, "host": ">=5,<6"})

    code, stdout, _stderr = _run("package", "validate", str(path), "--host", "5.1.0", "--json")
    assert code == 0
    assert json.loads(stdout) == {"ok": True, "checked": 1, "problems": []}

    code, stdout, _stderr = _run("package", "validate", str(tmp_path), "--host", "5.1.0", "--json")
    assert code == 0
    assert json.loads(stdout) == {"ok": True, "checked": 1, "problems": []}

    code, stdout, _stderr = _run("package", "validate", str(path), "--host", "5.1.0")
    assert code == 0
    assert "通过" in stdout
    assert str(path) in stdout


def test_validate_single_manifest_host_mismatch(tmp_path):
    path = _write_manifest(tmp_path / "xadmin.json", {**VALID_MANIFEST, "host": ">=9,<10"})

    code, stdout, stderr = _run("package", "validate", str(path), "--host", "5.1.0", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["checked"] == 1
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-PKG-206"]
    assert payload["problems"][0]["package"] == "acme-demo"
    assert payload["problems"][0]["path"] == str(path)
    assert "XADM-PKG-206" in stderr

    code, stdout, _stderr = _run("package", "validate", str(path), "--host", "9.5.0", "--json")
    assert code == 0
    assert json.loads(stdout)["ok"] is True


def test_validate_bad_json_missing_and_unknown_field(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    code, stdout, _stderr = _run("package", "validate", str(bad), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["checked"] == 1
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert payload["problems"][0]["path"] == str(bad)

    missing = tmp_path / "missing" / "xadmin.json"
    code, stdout, _stderr = _run("package", "validate", str(missing), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-101"

    unknown = _write_manifest(tmp_path / "unknown.json", {**VALID_MANIFEST, "unexpected": True})
    code, stdout, stderr = _run("package", "validate", str(unknown), "--host", "5.1.0", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-102"
    assert "XADM-PKG-102" in stderr


def test_validate_settings_schema_missing_invalid_and_valid(tmp_path):
    package_dir = tmp_path / "pkg"
    package_dir.mkdir()
    manifest_path = _write_manifest(
        package_dir / "xadmin.json",
        {
            **VALID_MANIFEST,
            "seeds": ["seeds"],
            "backend": {"apps": ["acme_demo"], "settingsSchema": "settings.schema.json"},
        },
    )

    code, stdout, _stderr = _run("package", "validate", str(manifest_path), "--host", "5.1.0", "--json")
    assert code == 1
    assert [item["code"] for item in json.loads(stdout)["problems"]] == ["XADM-PKG-101"]

    (package_dir / "settings.schema.json").write_text(
        json.dumps({"version": 1, "entries": [{"key": "DEMO_KEY", "type": "bogus"}]}),
        encoding="utf-8",
    )
    code, stdout, _stderr = _run("package", "validate", str(manifest_path), "--host", "5.1.0", "--json")
    assert code == 1
    assert [item["code"] for item in json.loads(stdout)["problems"]] == ["XADM-PKG-102"]

    seeds_dir = package_dir / "seeds"
    seeds_dir.mkdir()
    (seeds_dir / "manifest.json").write_text(
        json.dumps({"version": 1, "app": "acme_demo", "config_keys": ["DEMO_KEY"]}),
        encoding="utf-8",
    )
    (package_dir / "settings.schema.json").write_text(
        json.dumps({"version": 1, "entries": [{"key": "DEMO_KEY", "type": "string", "default": ""}]}),
        encoding="utf-8",
    )
    code, stdout, _stderr = _run("package", "validate", str(manifest_path), "--host", "5.1.0", "--json")
    assert code == 0
    assert json.loads(stdout) == {"ok": True, "checked": 1, "problems": []}


def test_validate_registry_reports_duplicates_and_missing_deps(monkeypatch):
    duplicate_a = _make_record("dup-pkg", apps=["dup_pkg"], entry="entry-a")
    duplicate_b = _make_record("dup-pkg", apps=["dup_pkg"], entry="entry-b")
    dependency = _make_record(
        "dep-pkg",
        apps=["dep_pkg"],
        requires=("ghost-pkg>=1",),
        modules=(ModuleDeclaration(id="dep_mod", depends=("missing_mod",)),),
        entry="dep",
    )
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [duplicate_a, duplicate_b, dependency])

    code, stdout, stderr = _run("package", "validate", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["checked"] == 3
    codes = {problem["code"] for problem in payload["problems"]}
    assert {"XADM-PKG-201", "XADM-PKG-203", "XADM-PKG-204"} <= codes
    assert "XADM-PKG-201" in stderr


def test_validate_registry_host_option_and_empty(monkeypatch):
    record = _make_record("host-pkg", host=">=9,<10")
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [record])

    code, stdout, _stderr = _run("package", "validate", "--json", "--host", "5.1.0")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["checked"] == 1
    assert payload["problems"][0]["code"] == "XADM-PKG-206"

    code, stdout, _stderr = _run("package", "validate", "--json", "--host", "9.9.0")
    assert code == 0
    registry_payload = json.loads(stdout)
    assert registry_payload["ok"] is True
    assert registry_payload["checked"] == 1
    assert registry_payload["problems"] == []
    assert registry_payload["deep"] is False
    assert "注册表模式不支持深度校验" in registry_payload["notice"]

    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [])
    code, stdout, _stderr = _run("package", "validate", "--json")
    assert code == 0
    empty_payload = json.loads(stdout)
    assert empty_payload["ok"] is True
    assert empty_payload["checked"] == 0
    assert empty_payload["problems"] == []
    assert empty_payload["deep"] is False
    assert "注册表模式不支持深度校验" in empty_payload["notice"]


def test_usage_errors_raise_command_error():
    with pytest.raises(CommandError):
        call_command("xadmin", "package", "show", stdout=io.StringIO(), stderr=io.StringIO())
    with pytest.raises(CommandError):
        call_command("xadmin", "package", "list", "--kind", "bogus", stdout=io.StringIO(), stderr=io.StringIO())
    with pytest.raises(CommandError):
        call_command("xadmin", stdout=io.StringIO(), stderr=io.StringIO())


def test_legacy_source_filters_are_rejected():
    for args in (
        ("package", "list", "--source", "v1-legacy"),
        ("package", "list", "--source", "legacy-app"),
    ):
        with pytest.raises(CommandError):
            call_command("xadmin", *args, stdout=io.StringIO(), stderr=io.StringIO())


def test_list_source_entry_point_filter_and_all_flag_removed(monkeypatch):
    records = [
        _make_record("local-pkg", source="xadmin.json", entry="local_pkg", manifest_path="/tmp/local/xadmin.json"),
        _make_record("entry-pkg", source="xadmin.json", entry="entry_pkg", manifest_path="/tmp/entry/xadmin.json"),
    ]
    from pathlib import Path

    _patch_registry(monkeypatch, records)
    monkeypatch.setattr(
        cli_package, "_entry_point_manifest_paths", lambda: {str(Path("/tmp/entry/xadmin.json").resolve())}
    )

    code, stdout, _stderr = _run("package", "list", "--json")
    assert code == 0
    assert {item["id"] for item in json.loads(stdout)["packages"]} == {"local-pkg", "entry-pkg"}

    code, stdout, _stderr = _run("package", "list", "--source", "entry-point", "--json")
    assert code == 0
    assert {item["id"] for item in json.loads(stdout)["packages"]} == {"entry-pkg"}

    with pytest.raises(CommandError):
        call_command("xadmin", "package", "list", "--all", stdout=io.StringIO(), stderr=io.StringIO())


def test_format_table_aligns_cjk_and_ascii_columns():
    from devtools.services.xadmin_cli.output import _display_width, format_table

    table = format_table(("名称", "版本"), [("中文名", "1.0.0"), ("abc", "2.0")])
    lines = table.splitlines()
    first_column_width = max(_display_width(cell) for cell in ("名称", "中文名", "abc"))
    separator_width = first_column_width + 2

    def second_column(line: str) -> str:
        width = 0
        for index, char in enumerate(line):
            if width >= separator_width:
                return line[index:]
            width += _display_width(char)
        return ""

    assert [second_column(line) for line in lines] == ["版本", "1.0.0", "2.0"]
