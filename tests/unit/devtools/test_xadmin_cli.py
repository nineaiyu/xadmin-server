# -*- coding: utf-8 -*-
"""统一插件 CLI（xadmin package list/show/validate/adopt/migrate-plugin）单测：JSON 协议、退出码与写盘行为。"""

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
    load_package_manifest,
    manifest_to_dict,
    validate_package_manifest,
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
        seeds=("seeds",) if source == "legacy-app" else (),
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


def _patch_legacy(monkeypatch, manifests):
    monkeypatch.setattr(cli_package, "legacy_builtin_manifests", lambda: list(manifests))


def _write_manifest(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _legacy_manifest():
    return PackageManifest(
        id="legacy-demo",
        name="Legacy Demo",
        version="5.1.1",
        kind="official",
        description="内置示例 app",
        modules=(
            ModuleDeclaration(id="core_auth", name="认证", level="core", owner="legacy_demo"),
            ModuleDeclaration(
                id="core_rbac",
                name="权限",
                level="standard",
                depends=("core_auth",),
                owner="legacy_demo",
            ),
        ),
        backend=BackendDeclaration(apps=("legacy_demo",)),
        seeds=("seeds",),
    )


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
        assert {"id", "name", "level", "depends", "owner"} <= set(sample["modules"][0])


def test_list_json_kind_and_source_filters(monkeypatch):
    records = [
        _make_record("acme-official", kind="official", source="xadmin.json"),
        _make_record("acme-third", kind="third-party", source="v1-legacy"),
        _make_record("identity", kind="official", source="legacy-app"),
    ]
    _patch_registry(monkeypatch, records)

    code, stdout, _stderr = _run("package", "list", "--json", "--kind", "official")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["count"] == 2
    assert {item["id"] for item in payload["packages"]} == {"acme-official", "identity"}

    code, stdout, _stderr = _run("package", "list", "--json", "--source", "v1-legacy")
    payload = json.loads(stdout)
    assert code == 0
    assert [item["id"] for item in payload["packages"]] == ["acme-third"]

    code, stdout, _stderr = _run("package", "list", "--json", "--source", "legacy-app")
    payload = json.loads(stdout)
    assert [item["id"] for item in payload["packages"]] == ["identity"]

    code, stdout, _stderr = _run("package", "list", "--json", "--kind", "official", "--source", "xadmin.json")
    payload = json.loads(stdout)
    assert [item["id"] for item in payload["packages"]] == ["acme-official"]

    code, stdout, _stderr = _run("package", "list", "--json", "--source", "builtin-legacy")
    payload = json.loads(stdout)
    assert [item["id"] for item in payload["packages"]] == ["identity"]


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
        _make_record("acme-third", kind="third-party", source="v1-legacy", registered=False),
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
        {"id": "acme_crm", "name": "CRM", "level": "optional", "depends": [], "owner": "acme_crm"}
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
    assert "模块ID" in stdout
    assert "acme_crm" in stdout
    assert "CRM" in stdout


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
    assert json.loads(stdout) == {"ok": True, "checked": 1, "problems": []}

    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [])
    code, stdout, _stderr = _run("package", "validate", "--json")
    assert code == 0
    assert json.loads(stdout) == {"ok": True, "checked": 0, "problems": []}


# ---------------------------------------------------------------- adopt


def test_adopt_json_preview(monkeypatch):
    _patch_legacy(monkeypatch, [_legacy_manifest()])

    code, stdout, _stderr = _run("package", "adopt", "legacy-demo", "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "legacy-demo"
    assert payload["written"] is None
    assert payload["problems"] == []
    manifest = payload["manifest"]
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "legacy-demo"
    assert manifest["name"] == "Legacy Demo"
    assert manifest["version"] == "5.1.1"
    assert manifest["kind"] == "official"
    assert manifest["backend"]["apps"] == ["legacy_demo"]
    assert [item["id"] for item in manifest["modules"]] == ["core_auth", "core_rbac"]
    assert manifest["modules"][1]["depends"] == ["core_auth"]
    assert manifest["seeds"] == ["seeds"]
    assert "root" not in manifest


def test_adopt_human_preview_prints_summary_and_json(monkeypatch):
    _patch_legacy(monkeypatch, [_legacy_manifest()])

    code, stdout, _stderr = _run("package", "adopt", "legacy-demo")

    assert code == 0
    assert "清单草案摘要" in stdout
    assert "legacy-demo" in stdout
    assert "预览模式" in stdout
    manifest = json.loads(stdout[stdout.index("{") :])
    assert manifest["id"] == "legacy-demo"
    assert manifest["backend"]["apps"] == ["legacy_demo"]


def test_adopt_output_writes_reloadable_manifest(monkeypatch, tmp_path):
    manifest = _legacy_manifest()
    _patch_legacy(monkeypatch, [manifest])
    target = tmp_path / "xadmin.json"

    code, stdout, _stderr = _run("package", "adopt", "legacy-demo", "--output", str(target), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["written"] == str(target)
    assert target.is_file()
    loaded = load_package_manifest(target)
    assert loaded.id == "legacy-demo"
    assert manifest_to_dict(loaded) == payload["manifest"]
    assert validate_package_manifest(loaded, host_version="5.1.0") == []


def test_adopt_human_output_reports_written_path(monkeypatch, tmp_path):
    _patch_legacy(monkeypatch, [_legacy_manifest()])
    target = tmp_path / "human.json"

    code, stdout, _stderr = _run("package", "adopt", "legacy-demo", "--output", str(target))

    assert code == 0
    assert "已写入" in stdout
    assert str(target) in stdout
    assert "legacy-demo" in stdout
    assert target.is_file()


def test_adopt_refuses_existing_output_and_force_overwrites(monkeypatch, tmp_path):
    _patch_legacy(monkeypatch, [_legacy_manifest()])
    target = tmp_path / "xadmin.json"
    target.write_text("existing-content", encoding="utf-8")

    code, stdout, stderr = _run("package", "adopt", "legacy-demo", "--output", str(target), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["written"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert target.read_text(encoding="utf-8") == "existing-content"
    assert "XADM-PKG-301" in stderr

    code, stdout, _stderr = _run("package", "adopt", "legacy-demo", "--output", str(target), "--force", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["written"] == str(target)
    assert json.loads(target.read_text(encoding="utf-8"))["id"] == "legacy-demo"


def test_adopt_write_failure_reports_generic_problem(monkeypatch, tmp_path):
    _patch_legacy(monkeypatch, [_legacy_manifest()])

    code, stdout, _stderr = _run("package", "adopt", "legacy-demo", "--output", str(tmp_path), "--force", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["written"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-001"


def test_adopt_unknown_app_returns_301(monkeypatch):
    _patch_legacy(monkeypatch, [])

    code, stdout, stderr = _run("package", "adopt", "ghost-app", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package_id"] == "ghost-app"
    assert payload["manifest"] is None
    assert payload["written"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert payload["problems"][0]["package"] == "ghost-app"
    assert "XADM-PKG-301" in stderr

    code, stdout, stderr = _run("package", "adopt", "ghost-app")
    assert code == 1
    assert stdout == ""
    assert "XADM-PKG-301" in stderr


def test_usage_errors_raise_command_error():
    with pytest.raises(CommandError):
        call_command("xadmin", "package", "show", stdout=io.StringIO(), stderr=io.StringIO())
    with pytest.raises(CommandError):
        call_command("xadmin", "package", "list", "--kind", "bogus", stdout=io.StringIO(), stderr=io.StringIO())
    with pytest.raises(CommandError):
        call_command("xadmin", stdout=io.StringIO(), stderr=io.StringIO())


# ---------------------------------------------------------------- migrate-plugin

MIGRATE_V1_PAYLOAD = {
    "id": "my_plugin",
    "name": "My Plugin",
    "version": "0.1.0",
    "description": "演示插件",
    "host": ">=5.0",
    "apps": ["my_plugin"],
    "frontend": {"extensions": "my-plugin"},
    "contracts": ["guarded_models"],
    "modules": ["my_plugin"],
    "requires": [],
}


def _write_v1_plugin(root, payload=None, *, with_seeds=True):
    directory = root / "my_plugin"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plugin.json").write_text(
        json.dumps(payload if payload is not None else MIGRATE_V1_PAYLOAD, ensure_ascii=False),
        encoding="utf-8",
    )
    if with_seeds:
        seeds = directory / "seeds"
        seeds.mkdir()
        (seeds / "manifest.json").write_text("{}", encoding="utf-8")
    return directory


def test_migrate_plugin_json_preview_maps_v1_to_v2(tmp_path):
    directory = _write_v1_plugin(tmp_path)

    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "my_plugin"
    assert payload["written"] is None
    assert payload["problems"] == []
    manifest = payload["manifest"]
    assert manifest["schemaVersion"] == 2
    assert manifest["id"] == "my_plugin"
    assert manifest["name"] == "My Plugin"
    assert manifest["version"] == "0.1.0"
    assert manifest["kind"] == "third-party"
    assert manifest["host"] == ">=5.0"
    assert manifest["backend"]["apps"] == ["my_plugin"]
    assert manifest["modules"][0]["id"] == "my_plugin"
    assert manifest["modules"][0]["level"] == "optional"
    assert manifest["contracts"]["provides"] == [{"name": "guarded_models", "version": "1"}]
    assert manifest["frontend"]["extensions"] == "my-plugin"
    assert manifest["seeds"] == ["seeds"]


def test_migrate_plugin_accepts_file_and_distribution_root(tmp_path):
    directory = _write_v1_plugin(tmp_path)

    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory / "plugin.json"), "--json")
    assert code == 0
    assert json.loads(stdout)["package_id"] == "my_plugin"

    code, stdout, _stderr = _run("package", "migrate-plugin", str(tmp_path), "--json")
    assert code == 0
    assert json.loads(stdout)["manifest"]["backend"]["apps"] == ["my_plugin"]


def test_migrate_plugin_output_writes_reloadable_valid_manifest(tmp_path):
    directory = _write_v1_plugin(tmp_path)
    target = tmp_path / "xadmin.json"

    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory), "--output", str(target), "--json")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["written"] == str(target)
    assert target.is_file()
    loaded = load_package_manifest(target)
    assert loaded.id == "my_plugin"
    assert loaded.name == "My Plugin"
    assert loaded.backend.apps == ("my_plugin",)
    assert loaded.frontend.extensions == "my-plugin"
    assert loaded.seeds == ("seeds",)
    assert loaded.modules[0].id == "my_plugin"
    assert json.loads(target.read_text(encoding="utf-8")) == payload["manifest"]
    assert validate_package_manifest(loaded, host_version="5.1.1", sdk_backend_version="1") == []


def test_migrate_plugin_refuses_existing_output_and_force_overwrites(tmp_path):
    directory = _write_v1_plugin(tmp_path)
    target = tmp_path / "xadmin.json"
    target.write_text("existing-content", encoding="utf-8")

    code, stdout, stderr = _run("package", "migrate-plugin", str(directory), "--output", str(target), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["written"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert target.read_text(encoding="utf-8") == "existing-content"
    assert "XADM-PKG-301" in stderr

    code, stdout, _stderr = _run(
        "package", "migrate-plugin", str(directory), "--output", str(target), "--force", "--json"
    )
    assert code == 0
    payload = json.loads(stdout)
    assert payload["written"] == str(target)
    assert json.loads(target.read_text(encoding="utf-8"))["id"] == "my_plugin"


def test_migrate_plugin_write_failure_reports_generic_problem(tmp_path):
    directory = _write_v1_plugin(tmp_path)
    target = tmp_path / "missing" / "xadmin.json"

    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory), "--output", str(target), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["written"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert not target.exists()
    assert not target.parent.exists(), "不得自动创建不存在的父目录"


def test_migrate_plugin_bad_v1_manifest_codes(tmp_path):
    bad_json = tmp_path / "bad" / "plugin.json"
    bad_json.parent.mkdir()
    bad_json.write_text("{not json", encoding="utf-8")
    code, stdout, stderr = _run("package", "migrate-plugin", str(bad_json), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["package_id"] == ""
    assert payload["manifest"] is None
    assert payload["written"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert "XADM-PKG-101" in stderr

    missing_field = dict(MIGRATE_V1_PAYLOAD)
    missing_field.pop("name")
    directory = _write_v1_plugin(tmp_path / "missing-field", missing_field, with_seeds=False)
    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-102"

    wrong_type = {**MIGRATE_V1_PAYLOAD, "frontend": ["not-object"]}
    directory = _write_v1_plugin(tmp_path / "wrong-type", wrong_type, with_seeds=False)
    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-102"

    code, stdout, _stderr = _run("package", "migrate-plugin", str(tmp_path / "no-such-dir"), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-101"


def test_migrate_plugin_validation_problem_blocks_write(tmp_path):
    directory = _write_v1_plugin(tmp_path, {**MIGRATE_V1_PAYLOAD, "host": ">=9,<10"})
    target = tmp_path / "xadmin.json"

    code, stdout, stderr = _run("package", "migrate-plugin", str(directory), "--output", str(target), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["written"] is None
    assert payload["manifest"]["id"] == "my_plugin"
    assert payload["problems"][0]["code"] == "XADM-PKG-206"
    assert "XADM-PKG-206" in stderr
    assert not target.exists()


def test_migrate_plugin_human_preview_and_written(tmp_path):
    directory = _write_v1_plugin(tmp_path)

    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory))
    assert code == 0
    assert "清单草案摘要" in stdout
    assert "my_plugin" in stdout
    assert "预览模式" in stdout
    manifest = json.loads(stdout[stdout.index("{") :])
    assert manifest["id"] == "my_plugin"

    target = tmp_path / "written.json"
    code, stdout, _stderr = _run("package", "migrate-plugin", str(directory), "--output", str(target))
    assert code == 0
    assert "已写入" in stdout
    assert str(target) in stdout
    assert target.is_file()
