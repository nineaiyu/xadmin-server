# -*- coding: utf-8 -*-
"""``xadmin package contracts`` 单测：JSON 协议形状、退出码、人类输出与空契约提示。"""

import io
import json

from django.core.management import call_command

from common.core.package import (
    ContractRef,
    ContractsDeclaration,
    PackageManifest,
    PackageRecord,
)
from devtools.services.xadmin_cli import contracts as cli_contracts

ENTRY_KEYS = {"name", "source", "providers", "requirements", "selected", "resolved"}
PROVIDER_KEYS = {"package", "version", "source"}
REQUIREMENT_KEYS = {"package", "version", "resolved", "selected"}


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _record(package_id, *, provides=(), requires=(), manifest_path=""):
    manifest = PackageManifest(
        id=package_id,
        name=f"{package_id} 名称",
        version="0.1.0",
        contracts=ContractsDeclaration(
            provides=tuple(ContractRef(name, version) for name, version in provides),
            requires=tuple(ContractRef(name, version) for name, version in requires),
        ),
    )
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=package_id,
        manifest_path=manifest_path,
    )


def _patch_records(monkeypatch, records):
    monkeypatch.setattr(cli_contracts, "discover_package_records", lambda: list(records))


def test_contracts_json_real_discovery_smoke():
    code, stdout, _stderr = _run("package", "contracts", "--json")

    payload = json.loads(stdout)
    assert set(payload) == {"ok", "count", "contracts", "problems"}
    assert payload["count"] == len(payload["contracts"])
    assert payload["ok"] is True
    assert payload["problems"] == []
    assert payload["count"] > 0
    assert code == 0
    entries = {entry["name"]: entry for entry in payload["contracts"]}
    assert entries["Menu"]["source"] == "core"
    assert {item["package"] for item in entries["UserInfo"]["providers"]} == {"", "identity"}
    assert {item["package"] for item in entries["DingTalkClient"]["providers"]} == {"", "integrations"}


def test_contracts_json_shape(monkeypatch):
    records = [
        _record("provider", provides=(("acme.widget", "1.2"),)),
        _record("consumer", requires=(("acme.widget", "1"), ("Menu", "1"))),
    ]
    _patch_records(monkeypatch, records)

    code, stdout, stderr = _run("package", "contracts", "--json")

    assert code == 0
    assert stderr == ""
    payload = json.loads(stdout)
    assert set(payload) == {"ok", "count", "contracts", "problems"}
    assert payload["ok"] is True
    assert payload["problems"] == []
    assert payload["count"] == 2
    entries = {entry["name"]: entry for entry in payload["contracts"]}
    assert [entry["name"] for entry in payload["contracts"]] == ["Menu", "acme.widget"]

    menu = entries["Menu"]
    assert set(menu) == ENTRY_KEYS
    assert menu["source"] == "core"
    assert menu["providers"] == [{"package": "", "version": "1", "source": "core"}]
    assert menu["requirements"] == [{"package": "consumer", "version": "1", "resolved": True, "selected": ""}]
    assert menu["selected"] == {"package": "", "version": "1"}
    assert menu["resolved"] is True

    widget = entries["acme.widget"]
    assert set(widget) == ENTRY_KEYS
    assert widget["source"] == "package"
    assert widget["providers"] == [{"package": "provider", "version": "1.2", "source": "package"}]
    assert widget["requirements"] == [{"package": "consumer", "version": "1", "resolved": True, "selected": "provider"}]
    assert widget["selected"] == {"package": "provider", "version": "1.2"}
    assert widget["resolved"] is True
    assert set(widget["providers"][0]) == PROVIDER_KEYS
    assert set(widget["requirements"][0]) == REQUIREMENT_KEYS


def test_contracts_json_problems_exit_one(monkeypatch):
    records = [
        _record(
            "consumer",
            requires=(("acme.missing", "1"),),
            manifest_path="/tmp/consumer/xadmin.json",
        )
    ]
    _patch_records(monkeypatch, records)

    code, stdout, stderr = _run("package", "contracts", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["count"] == 1
    assert payload["problems"] == [
        {
            "code": "XADM-PKG-205",
            "message": "contract acme.missing@1 未在核心契约或其他包 provides 中解析",
            "package": "consumer",
            "path": "/tmp/consumer/xadmin.json",
        }
    ]
    entry = payload["contracts"][0]
    assert entry["name"] == "acme.missing"
    assert entry["source"] == "package"
    assert entry["providers"] == []
    assert entry["selected"] is None
    assert entry["requirements"] == [{"package": "consumer", "version": "1", "resolved": False, "selected": ""}]
    assert entry["resolved"] is False
    assert "XADM-PKG-205" in stderr


def test_contracts_human_table(monkeypatch):
    records = [
        _record("provider", provides=(("acme.widget", "1.2"),)),
        _record("consumer", requires=(("acme.widget", "1"), ("Menu", "1"))),
    ]
    _patch_records(monkeypatch, records)

    code, stdout, _stderr = _run("package", "contracts")

    assert code == 0
    for column in ("契约", "来源", "提供方", "需求", "选中", "状态"):
        assert column in stdout
    assert "acme.widget" in stdout
    assert "provider@1.2" in stdout
    assert "Menu" in stdout
    assert "core@1" in stdout
    assert "已解析" in stdout
    assert "契约 2 个" in stdout


def test_contracts_human_empty_hint_and_json_empty(monkeypatch):
    _patch_records(monkeypatch, [])

    code, stdout, _stderr = _run("package", "contracts")
    assert code == 0
    assert "未发现契约声明" in stdout

    code, stdout, _stderr = _run("package", "contracts", "--json")
    assert code == 0
    assert json.loads(stdout) == {"ok": True, "count": 0, "contracts": [], "problems": []}
