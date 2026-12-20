# -*- coding: utf-8 -*-
"""CLI ``xadmin package validate`` 告警级问题语义守护：仅告警时保持 ok=true 并列出告警。"""

import io
import json

from common.core.package import ContractRef, ContractsDeclaration, PackageManifest, PackageRecord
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


def _record(package_id, provides):
    manifest = PackageManifest(
        id=package_id,
        name=package_id,
        version="0.1.0",
        kind="third-party",
        contracts=ContractsDeclaration(provides=tuple(ContractRef(name, version) for name, version in provides)),
    )
    return PackageRecord(manifest=manifest, source="xadmin.json", entry=package_id, registered=True)


def test_validate_keeps_ok_true_when_only_contract_warnings(monkeypatch):
    records = [
        _record("pkg-a", [("acme.widget", "1.0")]),
        _record("pkg-b", [("acme.widget", "1.1")]),
    ]
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: records)

    code, stdout, _stderr = _run("package", "validate", "--json", "--host", "5.1.0")

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["checked"] == 2
    assert len(payload["problems"]) == 1
    assert payload["problems"][0]["code"] == "XADM-PKG-210"
    assert payload["problems"][0]["severity"] == "warning"
    assert "pkg-a" in payload["problems"][0]["message"]
    assert "pkg-b" in payload["problems"][0]["message"]


def test_validate_fails_on_core_contract_conflict_error(monkeypatch):
    records = [_record("pkg-b", [("Menu", "1")])]
    monkeypatch.setattr(cli_package, "discover_package_records", lambda: records)

    code, stdout, _stderr = _run("package", "validate", "--json", "--host", "5.1.0")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-211"
    assert "severity" not in payload["problems"][0]
