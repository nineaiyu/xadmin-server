# -*- coding: utf-8 -*-
"""包列表 / 详情 / 自检对 ``registered`` 三态（True / False / None=不适用）的输出守护。"""

import io
import json

from common.core.package import PackageManifest, PackageRecord
from devtools.services.xadmin_cli import package as cli_package


def _run(*args):
    from django.core.management import call_command

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _record(package_id, registered):
    manifest = PackageManifest(id=package_id, name=package_id, version="0.1.0", kind="third-party")
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=package_id,
        manifest_path=f"/tmp/{package_id}/xadmin.json",
        registered=registered,
    )


def test_package_list_renders_tri_state_registered(monkeypatch):
    records = [_record("registered-pkg", True), _record("unregistered-pkg", False), _record("runtime-pkg", None)]
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: records)

    code, stdout, _stderr = _run("package", "list", "--json")
    assert code == 0
    payload = json.loads(stdout)
    by_id = {item["id"]: item["registered"] for item in payload["packages"]}
    assert by_id == {"registered-pkg": True, "unregistered-pkg": False, "runtime-pkg": None}

    code, stdout, _stderr = _run("package", "list")
    assert code == 0
    runtime_line = next(line for line in stdout.splitlines() if "runtime-pkg" in line)
    assert "不适用" in runtime_line


def test_package_show_renders_not_applicable(monkeypatch):
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [_record("runtime-pkg", None)])

    code, stdout, _stderr = _run("package", "show", "runtime-pkg", "--json")
    assert code == 0
    payload = json.loads(stdout)
    assert payload["package"]["registered"] is None

    code, stdout, _stderr = _run("package", "show", "runtime-pkg")
    assert code == 0
    assert "已注册：不适用" in stdout


def test_package_check_counts_only_true_as_registered(monkeypatch):
    records = [_record("registered-pkg", True), _record("unregistered-pkg", False), _record("runtime-pkg", None)]
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: records)

    code, stdout, _stderr = _run("package", "check", "--json")

    assert code == 0
    assert json.loads(stdout)["registered"] == 1


def test_package_show_exposes_publisher_metadata(monkeypatch):
    manifest = PackageManifest(
        id="meta-pkg",
        name="Meta",
        version="0.1.0",
        kind="third-party",
        authors=("Alice",),
        license="MIT",
        homepage="https://example.com/meta",
        repository="https://github.com/acme/meta",
        tags=("crm",),
        icon="assets/icon.png",
    )
    record = PackageRecord(manifest=manifest, source="xadmin.json", entry="meta-pkg", registered=True)
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: [record])

    code, stdout, _stderr = _run("package", "show", "meta-pkg", "--json")
    assert code == 0
    package = json.loads(stdout)["package"]
    assert package["authors"] == ["Alice"]
    assert package["license"] == "MIT"
    assert package["homepage"] == "https://example.com/meta"
    assert package["repository"] == "https://github.com/acme/meta"
    assert package["tags"] == ["crm"]
    assert package["icon"] == "assets/icon.png"

    code, stdout, _stderr = _run("package", "show", "meta-pkg")
    assert code == 0
    assert "作者：Alice" in stdout
    assert "许可证：MIT" in stdout
    assert "主页：https://example.com/meta" in stdout
    assert "仓库：https://github.com/acme/meta" in stdout
    assert "标签：crm" in stdout
    assert "图标：assets/icon.png" in stdout
