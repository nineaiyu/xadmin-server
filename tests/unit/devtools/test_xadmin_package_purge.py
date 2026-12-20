# -*- coding: utf-8 -*-
"""``xadmin package purge / restore`` 单测：计划、确认、备份 sidecar、事务删除、恢复与审计。"""

import hashlib
import io
import json
import re
import shutil
import warnings
from pathlib import Path

import pytest
from django.core.management import call_command

from audit.contracts import OperationLog
from common.core.package import BackendDeclaration, PackageManifest, PackageRecord
from demo.models import Book
from devtools.services.xadmin_cli import package_purge as purge

PURGE_PAYLOAD_KEYS = {
    "ok",
    "package_id",
    "dry_run",
    "backup",
    "models",
    "tables",
    "row_counts",
    "deleted_rows",
    "audit_log_id",
    "problems",
}
RESTORE_PAYLOAD_KEYS = {"ok", "backup", "restored", "audit_log_id", "problems"}


def _run(*args):
    """以 call_command 运行 xadmin，捕获退出码与 stdout/stderr。"""

    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _record(package_id="demo", version="1.0.0", apps=("demo",), name="演示应用"):
    manifest = PackageManifest(
        id=package_id,
        name=name,
        version=version,
        kind="official",
        backend=BackendDeclaration(apps=tuple(apps)),
    )
    return PackageRecord(
        manifest=manifest,
        source="xadmin.json",
        entry=package_id,
        manifest_path=f"/tmp/installed/{package_id}/xadmin.json",
        registered=True,
    )


class _FakeLogger:
    """捕获审计/告警日志调用（不依赖真实 logging 配置）。"""

    def __init__(self):
        self.messages = []

    def info(self, message, *args):
        self.messages.append(message % args if args else message)

    def warning(self, message, *args, **kwargs):
        self.messages.append(message % args if args else message)


def _create_book(superuser, name="purge-测试书", isbn="PURGE-ISBN-1"):
    return Book.objects.create(
        name=name,
        isbn=isbn,
        author="tester",
        admin=superuser,
        admin2=superuser,
    )


# ---------------------------------------------------------------- purge 计划 / 校验


def test_purge_unknown_package_returns_301(monkeypatch):
    monkeypatch.setattr(purge, "discover_package_records", lambda: [_record("other", apps=("other_app",))])

    code, stdout, stderr = _run("package", "purge", "ghost-pkg", "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert set(payload) == PURGE_PAYLOAD_KEYS
    assert payload["ok"] is False
    assert payload["package_id"] == "ghost-pkg"
    assert payload["dry_run"] is True
    assert payload["backup"] is None
    assert payload["models"] == []
    assert payload["tables"] == []
    assert payload["row_counts"] == {}
    assert payload["deleted_rows"] == 0
    assert payload["audit_log_id"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-301"
    assert "XADM-PKG-301" in stderr


@pytest.mark.django_db
def test_purge_dry_run_plans_without_deleting_or_writing(superuser, tmp_path):
    book = _create_book(superuser)
    backup_dir = tmp_path / "backups"

    code, stdout, stderr = _run(
        "package",
        "purge",
        "demo",
        "--dry-run",
        "--backup",
        str(backup_dir),
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert set(payload) == PURGE_PAYLOAD_KEYS
    assert payload["ok"] is True
    assert payload["package_id"] == "demo"
    assert payload["dry_run"] is True
    assert payload["backup"] is None
    assert payload["deleted_rows"] == 0
    assert payload["audit_log_id"] is None
    assert payload["problems"] == []
    assert "demo.Book" in payload["models"]
    assert "demo_book" in payload["tables"]
    assert payload["row_counts"]["demo.Book"] >= 1
    assert Book.objects.filter(pk=book.pk).exists()
    assert not backup_dir.exists()
    assert not OperationLog.objects.filter(module="devtools:package:purge").exists()


@pytest.mark.django_db
def test_purge_empty_plan_for_uninstalled_app(monkeypatch):
    monkeypatch.setattr(purge, "discover_package_records", lambda: [_record("ghost-pkg", apps=("ghost_app",))])

    code, stdout, stderr = _run("package", "purge", "ghost_app", "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["package_id"] == "ghost-pkg"
    assert payload["models"] == []
    assert payload["tables"] == []
    assert payload["row_counts"] == {}


@pytest.mark.django_db
def test_purge_resolves_removed_plugin_tombstone_dry_run_and_execute(monkeypatch, tmp_path):
    """remove 后（墓碑保留源码/清单、app 未装配）仍可定位并 purge：干跑 + 备份 + 确认删除。"""

    from django.conf import settings
    from django.db import connection

    from devtools.services.xadmin_cli import package_purge_removed as removed_runtime

    repo = Path(__file__).resolve().parents[3]
    source = repo / "examples" / "plugins" / "xadmin-demo-plugin" / "xadmin_demo_plugin"
    tombstone_dir = tmp_path / "plugins" / ".removed" / "xadmin_demo_plugin"
    shutil.copytree(source, tombstone_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    monkeypatch.setattr(settings, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(purge, "discover_package_records", lambda: [])
    record, tombstone = removed_runtime.resolve_removed_record("xadmin_demo_plugin")
    assert record is not None and tombstone is not None

    with removed_runtime.activate_removed_models(record, tombstone):
        from xadmin_demo_plugin.models import PluginNote

        with connection.schema_editor() as editor:
            editor.create_model(PluginNote)
        PluginNote.objects.create(title="墓中便签", content="内容")

    code, stdout, stderr = _run("package", "purge", "xadmin_demo_plugin", "--dry-run", "--json")
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["models"] == ["xadmin_demo_plugin.PluginNote"]
    assert payload["tables"] == ["xadmin_demo_plugin_pluginnote"]
    assert payload["row_counts"]["xadmin_demo_plugin.PluginNote"] == 1

    backup_dir = tmp_path / "backups"
    code, stdout, stderr = _run(
        "package",
        "purge",
        "xadmin_demo_plugin",
        "--backup",
        str(backup_dir),
        "--confirm",
        "xadmin_demo_plugin",
        "--json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["deleted_rows"] >= 1
    fixture = json.loads(Path(payload["backup"]).read_text(encoding="utf-8"))
    assert any(item.get("model") == "xadmin_demo_plugin.pluginnote" for item in fixture)

    with removed_runtime.activate_removed_models(record, tombstone):
        from xadmin_demo_plugin.models import PluginNote

        assert not PluginNote.objects.exists()


@pytest.mark.django_db
def test_purge_dry_run_count_failure_returns_001(monkeypatch):
    monkeypatch.setattr(purge, "_count_rows", lambda models: (_ for _ in ()).throw(RuntimeError("db down")))

    code, stdout, stderr = _run("package", "purge", "demo", "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-001"
    assert "db down" in payload["problems"][0]["message"]
    assert "XADM-PKG-001" in stderr


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("extra_args", "confirm_value"),
    [
        ([], ""),
        (["--backup", "{backup}"], ""),
        (["--confirm", "demo"], ""),
        (["--backup", "{backup}", "--confirm", "other-pkg"], "other-pkg"),
    ],
)
def test_purge_non_dry_run_requires_backup_and_matching_confirm(superuser, tmp_path, extra_args, confirm_value):
    book = _create_book(superuser)
    backup_dir = tmp_path / "backups"
    args = [arg.format(backup=backup_dir) for arg in extra_args]

    code, stdout, stderr = _run("package", "purge", "demo", *args, "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert set(payload) == PURGE_PAYLOAD_KEYS
    assert payload["ok"] is False
    assert payload["package_id"] == "demo"
    assert payload["dry_run"] is False
    assert payload["backup"] is None
    assert payload["deleted_rows"] == 0
    assert payload["audit_log_id"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-407"
    assert "XADM-PKG-407" in stderr
    assert Book.objects.filter(pk=book.pk).exists()
    assert not backup_dir.exists(), "确认校验失败不得创建备份目录或写盘"


# ---------------------------------------------------------------- purge 备份 / 删除 / 审计


@pytest.mark.django_db
def test_purge_backup_delete_and_restore_roundtrip(superuser, tmp_path):
    book = _create_book(superuser, name="往返书")
    backup_dir = tmp_path / "backups"

    code, stdout, stderr = _run(
        "package",
        "purge",
        "demo",
        "--backup",
        str(backup_dir),
        "--confirm",
        "demo",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert set(payload) == PURGE_PAYLOAD_KEYS
    assert payload["ok"] is True
    assert payload["package_id"] == "demo"
    assert payload["dry_run"] is False
    assert payload["problems"] == []
    backup_path = Path(payload["backup"])
    assert backup_path.is_file()
    assert backup_path.parent == backup_dir
    assert re.fullmatch(r"demo-\d{8}T\d{6}Z\.json", backup_path.name)
    fixture_items = json.loads(backup_path.read_text(encoding="utf-8"))
    assert isinstance(fixture_items, list)
    assert any(item.get("model") == "demo.book" for item in fixture_items)

    sidecar = backup_path.with_name(backup_path.name + ".meta.json")
    assert sidecar.is_file()
    meta = json.loads(sidecar.read_text(encoding="utf-8"))
    assert {
        "package_id",
        "version",
        "apps",
        "models",
        "tables",
        "row_counts",
        "backup_file",
        "sha256",
        "created_at",
    } <= set(meta)
    assert meta["package_id"] == "demo"
    assert meta["version"] == "1.0.0"
    assert meta["apps"] == ["demo"]
    assert "demo.Book" in meta["models"]
    assert "demo_book" in meta["tables"]
    assert meta["row_counts"]["demo.Book"] >= 1
    assert meta["backup_file"] == payload["backup"]
    assert meta["sha256"] == hashlib.sha256(backup_path.read_bytes()).hexdigest()
    assert meta["created_at"]

    assert payload["deleted_rows"] >= 1
    assert not Book.objects.filter(pk=book.pk).exists()
    assert payload["audit_log_id"] is not None
    purge_log = OperationLog.objects.get(pk=payload["audit_log_id"])
    assert "purge" in (purge_log.module or "")
    changes_text = "".join(
        str(value or "") for value in (purge_log.changes, purge_log.response_result, purge_log.body, purge_log.path)
    )
    assert payload["package_id"] in changes_text
    assert "1.0.0" in changes_text
    assert payload["backup"] in changes_text
    assert str(payload["deleted_rows"]) in changes_text

    code, stdout, stderr = _run("package", "restore", payload["backup"], "--json")

    assert code == 0, stderr
    restored = json.loads(stdout)
    assert set(restored) == RESTORE_PAYLOAD_KEYS
    assert restored["ok"] is True
    assert restored["restored"] is True
    assert restored["backup"] == payload["backup"]
    assert restored["problems"] == []
    assert restored["audit_log_id"] is not None
    assert Book.objects.filter(pk=book.pk, name="往返书").exists()
    restore_log = OperationLog.objects.get(pk=restored["audit_log_id"])
    assert "restore" in (restore_log.module or "")
    assert payload["backup"] in (restore_log.path or "")
    restore_changes = json.loads(restore_log.changes or "{}")
    assert restore_changes["package_id"] == "demo"
    assert restore_changes["version"] == "1.0.0"


@pytest.mark.django_db
def test_purge_backup_failure_returns_408_without_deleting(monkeypatch, superuser, tmp_path):
    book = _create_book(superuser)
    monkeypatch.setattr(purge, "call_command", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("dump boom")))
    backup_dir = tmp_path / "backups"

    code, stdout, stderr = _run(
        "package",
        "purge",
        "demo",
        "--backup",
        str(backup_dir),
        "--confirm",
        "demo",
        "--json",
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["deleted_rows"] == 0
    assert payload["backup"] is None
    assert payload["audit_log_id"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-408"
    assert "dump boom" in payload["problems"][0]["message"]
    assert "XADM-PKG-408" in stderr
    assert Book.objects.filter(pk=book.pk).exists()
    assert not OperationLog.objects.filter(module="devtools:package:purge").exists()


@pytest.mark.django_db
def test_purge_delete_failure_returns_425_and_keeps_data_and_backup(monkeypatch, superuser, tmp_path):
    book = _create_book(superuser)
    monkeypatch.setattr(purge, "_delete_models", lambda models: (_ for _ in ()).throw(RuntimeError("delete boom")))
    backup_dir = tmp_path / "backups"

    code, stdout, stderr = _run(
        "package",
        "purge",
        "demo",
        "--backup",
        str(backup_dir),
        "--confirm",
        "demo",
        "--json",
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["deleted_rows"] == 0
    assert payload["backup"] is not None
    assert Path(payload["backup"]).is_file()
    assert payload["audit_log_id"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-425"
    assert "delete boom" in payload["problems"][0]["message"]
    assert "XADM-PKG-425" in stderr
    assert Book.objects.filter(pk=book.pk).exists()
    assert not OperationLog.objects.filter(module="devtools:package:purge").exists()


@pytest.mark.django_db
def test_purge_audit_failure_only_warns(monkeypatch, superuser, tmp_path):
    book = _create_book(superuser)

    class _BrokenLogs:
        def create(self, **kwargs):
            raise RuntimeError("audit boom")

    class _BrokenOperationLog:
        objects = _BrokenLogs()

    fake_logger = _FakeLogger()
    monkeypatch.setattr(purge, "OperationLog", _BrokenOperationLog)
    monkeypatch.setattr(purge, "logger", fake_logger)
    backup_dir = tmp_path / "backups"

    code, stdout, _stderr = _run(
        "package",
        "purge",
        "demo",
        "--backup",
        str(backup_dir),
        "--confirm",
        "demo",
        "--json",
    )

    assert code == 0
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["audit_log_id"] is None
    assert payload["deleted_rows"] >= 1
    assert not Book.objects.filter(pk=book.pk).exists()
    assert any("审计" in message for message in fake_logger.messages)


# ---------------------------------------------------------------- restore 校验 / 失败 / 空列表


@pytest.mark.django_db
def test_restore_missing_or_invalid_backup_returns_408(tmp_path):
    missing = tmp_path / "not-exist.json"
    code, stdout, stderr = _run("package", "restore", str(missing), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert set(payload) == RESTORE_PAYLOAD_KEYS
    assert payload == {
        "ok": False,
        "backup": str(missing),
        "restored": False,
        "audit_log_id": None,
        "problems": [
            {
                "code": "XADM-PKG-408",
                "message": payload["problems"][0]["message"],
                "path": str(missing),
            }
        ],
    }
    assert "XADM-PKG-408" in stderr

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    code, stdout, _stderr = _run("package", "restore", str(bad_json), "--json")
    assert code == 1
    assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-408"

    not_list = tmp_path / "object.json"
    not_list.write_text('{"model": "demo.book"}', encoding="utf-8")
    code, stdout, _stderr = _run("package", "restore", str(not_list), "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["restored"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-408"


@pytest.mark.django_db
def test_restore_empty_fixture_list_is_valid(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_text("[]", encoding="utf-8")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        code, stdout, stderr = _run("package", "restore", str(empty), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert set(payload) == RESTORE_PAYLOAD_KEYS
    assert payload["ok"] is True
    assert payload["restored"] is True
    assert payload["problems"] == []
    assert payload["audit_log_id"] is not None
    assert not any("No fixture data found" in str(item.message) for item in caught)


@pytest.mark.django_db
def test_restore_loaddata_failure_returns_425(monkeypatch, tmp_path):
    backup = tmp_path / "demo-backup.json"
    backup.write_text('[{"model": "demo.book", "pk": 999, "fields": {}}]', encoding="utf-8")
    monkeypatch.setattr(
        purge,
        "call_command",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("load boom")),
    )

    code, stdout, stderr = _run("package", "restore", str(backup), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert set(payload) == RESTORE_PAYLOAD_KEYS
    assert payload["ok"] is False
    assert payload["restored"] is False
    assert payload["audit_log_id"] is None
    assert payload["problems"][0]["code"] == "XADM-PKG-425"
    assert "load boom" in payload["problems"][0]["message"]
    assert "XADM-PKG-425" in stderr
    assert not OperationLog.objects.filter(module="devtools:package:restore").exists()


# ---------------------------------------------------------------- 人类模式输出


@pytest.mark.django_db
def test_purge_and_restore_human_output(superuser, tmp_path):
    book = _create_book(superuser)
    backup_dir = tmp_path / "backups"

    code, stdout, _stderr = _run("package", "purge", "demo", "--dry-run")
    assert code == 0
    assert "[xadmin package purge]" in stdout
    assert "demo" in stdout
    assert "demo.Book" in stdout
    assert "demo_book" in stdout
    assert "dry-run" in stdout
    assert "未删除任何数据" in stdout

    code, stdout, _stderr = _run(
        "package",
        "purge",
        "demo",
        "--backup",
        str(backup_dir),
        "--confirm",
        "demo",
    )
    assert code == 0
    assert "[xadmin package purge]" in stdout
    assert "备份文件：" in stdout
    assert str(backup_dir) in stdout
    assert "删除行数：" in stdout
    assert "备份保留" in stdout
    assert "restore" in stdout
    assert not Book.objects.filter(pk=book.pk).exists()

    backup_file = next(
        path for path in backup_dir.iterdir() if path.name.endswith(".json") and ".meta." not in path.name
    )
    code, stdout, _stderr = _run("package", "restore", str(backup_file))
    assert code == 0
    assert "[xadmin package restore]" in stdout
    assert str(backup_file) in stdout
    assert "已恢复" in stdout
    assert Book.objects.filter(pk=book.pk).exists()


def test_restore_rejects_backup_with_mismatched_sidecar_sha256(tmp_path):
    backup = tmp_path / "demo-backup.json"
    backup.write_text("[]\n", encoding="utf-8")
    sidecar = tmp_path / "demo-backup.json.meta.json"
    sidecar.write_text(
        json.dumps({"package_id": "demo", "sha256": hashlib.sha256(backup.read_bytes()).hexdigest()}),
        encoding="utf-8",
    )
    backup.write_text('[{"model": "demo.book", "pk": 1, "fields": {}}]\n', encoding="utf-8")

    code, stdout, stderr = _run("package", "restore", str(backup), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["restored"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-408"
    assert "sha256" in payload["problems"][0]["message"]
    assert "重新执行 purge" in payload["problems"][0]["message"]
    assert "XADM-PKG-408" in stderr
