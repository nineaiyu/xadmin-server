# -*- coding: utf-8 -*-
"""``xadmin runtime ...`` CLI 单测：JSON 协议、stdout 纯净、退出码、启停 / 重载 / 安装升级."""

from __future__ import annotations

import io
import json
import time

import pytest
from django.core.management import call_command

from common.core.plugin.storage import (
    InMemoryStorageBackend,
    get_storage_backend,
    register_storage_backend,
)
from devtools.services.plugin_runtime_store import read_state, state_file
from devtools.services.xadmin_cli.runtime import run_health
from tests.unit.devtools._plugin_runtime_helpers import (
    build_plugin_archive,
    clean_runtime_globals,  # noqa: F401 自动清理插件进程级单例
    plugin_source,
    write_plugin,
)


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _write_runtime_plugin(root, package_id="acme_cli", value="v1", **kwargs):
    return write_plugin(root, package_id, source=plugin_source(value, search=True), **kwargs)


class TestListStatusHealth:
    def test_list_is_read_only_and_reports_order(self, tmp_path):
        _write_runtime_plugin(tmp_path, "acme_a", requires=())
        _write_runtime_plugin(tmp_path, "acme_b", requires=("acme_a>=1",))

        code, stdout, stderr = _run("runtime", "list", "--dir", str(tmp_path), "--json")

        assert code == 0, stderr
        payload = json.loads(stdout)
        assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
        assert payload["ok"] is True
        assert payload["dir"] == str(tmp_path.resolve())
        assert payload["order"].index("acme_a") < payload["order"].index("acme_b")
        ids = {item["id"] for item in payload["plugins"]}
        assert ids == {"acme_a", "acme_b"}
        assert all(item["state"] == "discovered" for item in payload["plugins"])
        assert all(item["enabled"] is False for item in payload["plugins"])
        assert not state_file(tmp_path).exists()

    def test_list_reports_problems_and_exit_one(self, tmp_path):
        bad = tmp_path / "broken_pkg"
        bad.mkdir()
        (bad / "xadmin.json").write_text("{bad", encoding="utf-8")
        code, stdout, stderr = _run("runtime", "list", "--dir", str(tmp_path), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert any(problem["code"] == "XADM-PKG-101" for problem in payload["problems"])
        assert "XADM-PKG-101" in stderr

    def test_list_human_output(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, _stderr = _run("runtime", "list", "--dir", str(tmp_path))
        assert code == 0
        assert "[xadmin runtime list]" in stdout
        assert "acme_cli" in stdout
        assert "加载顺序" in stdout

    def test_list_empty_hint(self, tmp_path):
        code, stdout, _stderr = _run("runtime", "list", "--dir", str(tmp_path))
        assert code == 0
        assert "未发现运行时插件" in stdout

    def test_status_json_and_missing(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, stderr = _run("runtime", "status", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["id"] == "acme_cli"
        assert payload["available"] is True
        assert payload["manifest"]["id"] == "acme_cli"
        assert "counts" in payload["health"]
        assert payload["health"]["plugins"] == []
        assert "problems" in payload

        code, stdout, stderr = _run("runtime", "status", "ghost", "--dir", str(tmp_path), "--json")
        assert code == 1
        missing = json.loads(stdout)
        assert missing["ok"] is False
        assert missing["problems"][0]["code"] == "XADM-PKG-301"
        assert "XADM-PKG-301" in stderr

    def test_status_human_output(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, _stderr = _run("runtime", "status", "acme_cli", "--dir", str(tmp_path))
        assert code == 0
        assert "[xadmin runtime status] acme_cli" in stdout
        assert "状态：discovered" in stdout

    def test_list_and_status_expose_runtime_declaration_fields(self, tmp_path):
        write_plugin(
            tmp_path,
            "acme_decl",
            source=plugin_source("v1", search=True),
            runtime={"capabilities": ["routes", "menus"]},
        )
        write_plugin(tmp_path, "acme_dual", source=plugin_source("v2", search=True), apps=("acme_dual_app",))

        code, stdout, stderr = _run("runtime", "list", "--dir", str(tmp_path), "--json")
        assert code == 0, stderr
        plugins = {item["id"]: item for item in json.loads(stdout)["plugins"]}
        assert plugins["acme_decl"]["runtime_capabilities"] == ["routes", "menus"]
        assert plugins["acme_decl"]["requires_restart"] is False
        assert plugins["acme_dual"]["runtime_capabilities"] == []
        assert plugins["acme_dual"]["requires_restart"] is True

        code, stdout, _stderr = _run("runtime", "list", "--dir", str(tmp_path))
        assert code == 0
        assert "运行时能力" in stdout and "需重启" in stdout
        assert "routes,menus" in stdout

        code, stdout, stderr = _run("runtime", "status", "acme_decl", "--dir", str(tmp_path), "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["runtime_capabilities"] == ["routes", "menus"]
        assert payload["requires_restart"] is False

        code, stdout, _stderr = _run("runtime", "status", "acme_decl", "--dir", str(tmp_path))
        assert code == 0
        assert "运行时能力：routes,menus" in stdout
        assert "需重启：否" in stdout

        code, stdout, _stderr = _run("runtime", "status", "acme_dual", "--dir", str(tmp_path))
        assert code == 0
        assert "运行时能力：-" in stdout
        assert "需重启：是" in stdout

    def test_health_json_and_human(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, _stderr = _run("runtime", "health", "--dir", str(tmp_path), "--json")
        assert code == 0
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["watching"] is False
        assert payload["perspective"] == "current-cli-process"
        assert "当前 CLI 进程视角" in payload["note"]
        assert "GET /api/xadmin/plugins/health" in payload["note"]
        assert payload["counts"]["total"] == 1
        assert "manager" in payload
        watcher = payload["watcher"]
        assert watcher["interval"] is None
        assert watcher["polls"] == 0 and watcher["failures"] == 0
        assert watcher["watcher_alive"] is False and watcher["watcher_threads"] == 0

        code, stdout, _stderr = _run("runtime", "health", "--dir", str(tmp_path))
        assert code == 0
        assert "[xadmin runtime health]" in stdout
        assert "当前 CLI 进程视角" in stdout
        assert "GET /api/xadmin/plugins/health" in stdout
        assert "插件：总数 1" in stdout
        assert "轮询统计" in stdout


class TestEnableDisableReload:
    def test_enable_disable_json_persists_state(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, stderr = _run("runtime", "enable", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["plugin"]["enabled"] is True
        assert read_state(tmp_path)["enabled"] == ["acme_cli"]

        code, stdout, _stderr = _run("runtime", "status", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 0
        status = json.loads(stdout)
        assert status["state"] == "enabled"
        assert status["service_count"] >= 1
        assert status["extensions"][0]["point_id"] == "core.search.provider"

        code, stdout, stderr = _run("runtime", "disable", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 0, stderr
        assert json.loads(stdout)["plugin"]["enabled"] is False
        assert read_state(tmp_path)["enabled"] == []

    def test_enable_unknown_exit_one_with_code(self, tmp_path):
        code, stdout, stderr = _run("runtime", "enable", "ghost", "--dir", str(tmp_path), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-301"
        assert "XADM-PKG-301" in stderr
        assert not state_file(tmp_path).exists()

    def test_disable_unknown_exit_one_and_human_success(self, tmp_path):
        code, _stdout, _stderr = _run("runtime", "disable", "ghost", "--dir", str(tmp_path), "--json")
        assert code == 1

        _write_runtime_plugin(tmp_path)
        code, stdout, _stderr = _run("runtime", "enable", "acme_cli", "--dir", str(tmp_path))
        assert code == 0
        assert "[xadmin runtime enable] acme_cli" in stdout

    def test_reload_picks_up_modified_source(self, tmp_path):
        plugin_dir = _write_runtime_plugin(tmp_path, value="v1")
        code, _stdout, _stderr = _run("runtime", "enable", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 0
        time.sleep(0.01)
        (plugin_dir / "plugin.py").write_text(plugin_source("v2", search=True), encoding="utf-8")

        code, stdout, stderr = _run("runtime", "reload", "acme_cli", "--dir", str(tmp_path), "--json")

        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["state"] == "enabled"
        assert payload["plugin"]["enabled"] is True
        assert read_state(tmp_path)["enabled"] == ["acme_cli"]

    def test_reload_unknown_human_returns_exit_one(self, tmp_path):
        code, stdout, stderr = _run("runtime", "reload", "ghost", "--dir", str(tmp_path))
        assert code == 1
        assert stdout == ""
        assert "XADM-PKG-301" in stderr


class TestArchiveCommands:
    def test_install_conflict_force_and_upgrade(self, tmp_path):
        staging = tmp_path / "staging"
        v1 = write_plugin(staging, "acme_cli", version="0.1.0", source=plugin_source("v1", search=True))
        archive_v1 = build_plugin_archive(v1, tmp_path / "archives" / "acme_cli-0.1.0.xadminpkg")
        root = tmp_path / "runtime"

        code, stdout, stderr = _run("runtime", "install", str(archive_v1), "--dir", str(root), "--enable", "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["package_id"] == "acme_cli"
        assert payload["enabled"] is True
        assert (root / "acme_cli" / "xadmin.json").is_file()
        assert read_state(root)["enabled"] == ["acme_cli"]

        code, stdout, stderr = _run("runtime", "install", str(archive_v1), "--dir", str(root), "--json")
        assert code == 1
        conflict = json.loads(stdout)
        assert conflict["ok"] is False
        assert conflict["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-409" in stderr

        code, stdout, _stderr = _run("runtime", "install", str(archive_v1), "--dir", str(root), "--force", "--json")
        assert code == 0
        assert json.loads(stdout)["ok"] is True

        v2_staging = tmp_path / "staging_v2"
        v2 = write_plugin(v2_staging, "acme_cli", version="0.2.0", source=plugin_source("v2", search=True))
        archive_v2 = build_plugin_archive(v2, tmp_path / "archives" / "acme_cli-0.2.0.xadminpkg")
        code, stdout, stderr = _run("runtime", "upgrade", str(archive_v2), "--dir", str(root), "--json")
        assert code == 0, stderr
        upgraded = json.loads(stdout)
        assert upgraded["ok"] is True
        assert upgraded["version"] == "0.2.0"
        assert upgraded["enabled"] is True
        assert read_state(root)["enabled"] == ["acme_cli"]

        code, stdout, _stderr = _run("runtime", "status", "acme_cli", "--dir", str(root), "--json")
        assert code == 0
        assert json.loads(stdout)["version"] == "0.2.0"

    def test_rollback_restores_previous_version_and_keeps_enabled(self, tmp_path):
        staging = tmp_path / "staging"
        v1 = write_plugin(staging, "acme_cli", version="0.1.0", source=plugin_source("v1", search=True))
        archive_v1 = build_plugin_archive(v1, tmp_path / "archives" / "acme_cli-0.1.0.xadminpkg")
        root = tmp_path / "runtime"
        code, _stdout, stderr = _run("runtime", "install", str(archive_v1), "--dir", str(root), "--enable", "--json")
        assert code == 0, stderr

        v2 = write_plugin(staging, "acme_cli_v2", version="0.2.0", source=plugin_source("v2", search=True))
        (v2 / "xadmin.json").write_text(
            (v2 / "xadmin.json").read_text(encoding="utf-8").replace('"acme_cli_v2"', '"acme_cli"'),
            encoding="utf-8",
        )
        archive_v2 = build_plugin_archive(v2, tmp_path / "archives" / "acme_cli-0.2.0.xadminpkg")
        code, _stdout, stderr = _run("runtime", "upgrade", str(archive_v2), "--dir", str(root), "--json")
        assert code == 0, stderr

        code, stdout, stderr = _run("runtime", "rollback", "acme_cli", "--dir", str(root), "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["action"] == "rollback"
        assert payload["plugin"]["enabled"] is True
        assert payload["plugin"]["version"] == "0.1.0"
        assert read_state(root)["enabled"] == ["acme_cli"]
        assert "VALUE = 'v1'" in (root / "acme_cli" / "plugin.py").read_text(encoding="utf-8")
        assert any((root / ".history" / "acme_cli").iterdir())

        code, stdout, _stderr = _run("runtime", "status", "acme_cli", "--dir", str(root), "--json")
        assert code == 0
        status = json.loads(stdout)
        assert status["version"] == "0.1.0"
        assert status["state"] == "enabled"

        code, stdout, _stderr = _run("runtime", "rollback", "acme_cli", "--dir", str(root))
        assert code == 0
        assert "[xadmin runtime rollback] acme_cli" in stdout
        assert "版本 0.2.0" in stdout

    def test_rollback_without_history_returns_structured_failure(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, stderr = _run("runtime", "rollback", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["action"] == "rollback"
        assert payload["problems"][0]["code"] == "XADM-PKG-409"
        assert "XADM-PKG-409" in stderr
        assert (tmp_path / "acme_cli" / "xadmin.json").is_file()

    def test_rollback_unknown_plugin_returns_301(self, tmp_path):
        code, stdout, stderr = _run("runtime", "rollback", "ghost", "--dir", str(tmp_path), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["problems"][0]["code"] == "XADM-PKG-301"
        assert "XADM-PKG-301" in stderr

    def test_install_missing_archive_and_human_success(self, tmp_path):
        root = tmp_path / "runtime"
        code, stdout, stderr = _run(
            "runtime", "install", str(tmp_path / "absent.xadminpkg"), "--dir", str(root), "--json"
        )
        assert code == 1
        assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-401"
        assert "XADM-PKG-401" in stderr

        staging = write_plugin(tmp_path / "staging", "acme_cli", source=plugin_source("v1"))
        archive = build_plugin_archive(staging, tmp_path / "acme_cli.xadminpkg")
        code, stdout, _stderr = _run("runtime", "install", str(archive), "--dir", str(root))
        assert code == 0
        assert "[xadmin runtime install] acme_cli" in stdout
        assert "runtime enable acme_cli" in stdout


class TestRuntimeVerify:
    @pytest.mark.django_db
    def test_verify_ok_tampered_and_unknown(self, tmp_path):
        staging = write_plugin(
            tmp_path / "staging",
            "acme_cli",
            version="0.1.0",
            source=plugin_source("v1", search=True),
        )
        archive = build_plugin_archive(staging, tmp_path / "archives" / "acme_cli-0.1.0.xadminpkg")
        root = tmp_path / "runtime"
        code, _stdout, stderr = _run("runtime", "install", str(archive), "--dir", str(root), "--enable", "--json")
        assert code == 0, stderr

        code, stdout, stderr = _run("runtime", "verify", "acme_cli", "--dir", str(root), "--json")
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
        assert payload["ok"] is True
        assert payload["package_id"] == "acme_cli"
        assert payload["integrity"] == "ok"
        assert payload["problems"] == []

        code, stdout, _stderr = _run("runtime", "verify", "acme_cli", "--dir", str(root))
        assert code == 0
        assert "[xadmin runtime verify] acme_cli" in stdout
        assert "完整性：ok" in stdout

        (root / "acme_cli" / "plugin.py").write_text(plugin_source("tampered", search=True), encoding="utf-8")
        code, stdout, stderr = _run("runtime", "verify", "acme_cli", "--dir", str(root), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["integrity"] == "mismatch"
        assert payload["problems"][0]["code"] == "XADM-PKG-402"
        assert "XADM-PKG-402" in stderr

        code, stdout, stderr = _run("runtime", "verify", "ghost", "--dir", str(root), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-301"
        assert "XADM-PKG-301" in stderr


class TestClearStorage:
    @pytest.fixture(autouse=True)
    def _memory_backend(self):
        previous = get_storage_backend()
        backend = InMemoryStorageBackend()
        register_storage_backend(backend)
        yield backend
        register_storage_backend(previous)

    @staticmethod
    def _seed(backend, package_id="acme_cli"):
        backend.set(package_id, "items", "a", {"v": 1})
        backend.set(package_id, "items", "b", {"v": 2})
        backend.set(package_id, "other", "c", {"v": 3})

    def test_dry_run_counts_without_deleting(self, tmp_path, _memory_backend):
        self._seed(_memory_backend)
        code, stdout, stderr = _run(
            "runtime",
            "clear-storage",
            "acme_cli",
            "--dir",
            str(tmp_path),
            "--dry-run",
            "--json",
        )

        assert code == 0, stderr
        payload = json.loads(stdout)
        assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
        assert payload["ok"] is True
        assert payload["package_id"] == "acme_cli"
        assert payload["collection"] is None
        assert payload["dry_run"] is True
        assert payload["matched"] == 3
        assert payload["deleted"] == 0
        assert payload["problems"] == []
        assert _memory_backend.count_package("acme_cli") == 3

    def test_requires_exact_confirm_unless_dry_run(self, tmp_path, _memory_backend):
        self._seed(_memory_backend)
        for extra in ((), ("--confirm", "other"), ("--confirm", "ACME_CLI")):
            code, stdout, stderr = _run(
                "runtime",
                "clear-storage",
                "acme_cli",
                "--dir",
                str(tmp_path),
                *extra,
                "--json",
            )
            assert code == 1
            payload = json.loads(stdout)
            assert payload["ok"] is False
            assert payload["deleted"] == 0
            assert payload["problems"][0]["code"] == "XADM-PKG-407"
            assert "XADM-PKG-407" in stderr
        assert _memory_backend.count_package("acme_cli") == 3

    def test_clear_collection_and_all_collections(self, tmp_path, _memory_backend):
        self._seed(_memory_backend)
        _memory_backend.set("acme_other", "items", "a", {"v": 9})

        code, stdout, stderr = _run(
            "runtime",
            "clear-storage",
            "acme_cli",
            "--collection",
            "items",
            "--confirm",
            "acme_cli",
            "--dir",
            str(tmp_path),
            "--json",
        )
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["collection"] == "items"
        assert payload["dry_run"] is False
        assert payload["matched"] == 2
        assert payload["deleted"] == 2
        assert _memory_backend.count_package("acme_cli", "items") == 0
        assert _memory_backend.count_package("acme_cli", "other") == 1

        code, stdout, stderr = _run(
            "runtime",
            "clear-storage",
            "acme_cli",
            "--confirm",
            "acme_cli",
            "--dir",
            str(tmp_path),
            "--json",
        )
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["deleted"] == 1
        assert _memory_backend.count_package("acme_cli") == 0
        assert _memory_backend.count_package("acme_other") == 1

    def test_clear_without_plugin_dir_and_empty_is_idempotent(self, tmp_path, _memory_backend):
        missing_dir = tmp_path / "absent_runtime"
        code, stdout, stderr = _run(
            "runtime",
            "clear-storage",
            "ghost_pkg",
            "--confirm",
            "ghost_pkg",
            "--dir",
            str(missing_dir),
            "--json",
        )
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["matched"] == 0
        assert payload["deleted"] == 0
        assert not missing_dir.exists()

    def test_invalid_collection_and_empty_id(self, tmp_path, _memory_backend):
        for bad_collection in ("", "   ", "c" * 129):
            code, stdout, stderr = _run(
                "runtime",
                "clear-storage",
                "acme_cli",
                "--collection",
                bad_collection,
                "--dry-run",
                "--dir",
                str(tmp_path),
                "--json",
            )
            assert code == 1
            payload = json.loads(stdout)
            assert payload["ok"] is False
            assert payload["problems"][0]["code"] == "XADM-PKG-409"
            assert "XADM-PKG-409" in stderr

        code, stdout, _stderr = _run(
            "runtime",
            "clear-storage",
            "   ",
            "--dry-run",
            "--dir",
            str(tmp_path),
            "--json",
        )
        assert code == 1
        assert json.loads(stdout)["problems"][0]["code"] == "XADM-PKG-102"

    def test_human_output(self, tmp_path, _memory_backend):
        self._seed(_memory_backend)
        code, stdout, _stderr = _run(
            "runtime",
            "clear-storage",
            "acme_cli",
            "--dry-run",
            "--dir",
            str(tmp_path),
        )
        assert code == 0
        assert "[xadmin runtime clear-storage] acme_cli" in stdout
        assert "dry-run 命中 3 条" in stdout

        code, stdout, _stderr = _run(
            "runtime",
            "clear-storage",
            "acme_cli",
            "--collection",
            "items",
            "--confirm",
            "acme_cli",
            "--dir",
            str(tmp_path),
        )
        assert code == 0
        assert "集合 items" in stdout
        assert "已清理 2 条" in stdout


class TestRuntimeRemove:
    def test_remove_requires_matching_confirm(self, tmp_path):
        _write_runtime_plugin(tmp_path, "acme_cli")
        code, stdout, stderr = _run("runtime", "remove", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-407"
        assert (tmp_path / "acme_cli").is_dir()
        assert "XADM-PKG-407" in stderr

    def test_remove_deletes_plugin_state_and_directory(self, tmp_path):
        _write_runtime_plugin(tmp_path, "acme_cli")
        code, _stdout, stderr = _run("runtime", "enable", "acme_cli", "--dir", str(tmp_path), "--json")
        assert code == 0, stderr
        assert "acme_cli" in read_state(tmp_path)["enabled"]

        code, stdout, stderr = _run(
            "runtime",
            "remove",
            "acme_cli",
            "--confirm",
            "acme_cli",
            "--dir",
            str(tmp_path),
            "--json",
        )
        assert code == 0, stderr
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["action"] == "remove"
        assert payload["package_id"] == "acme_cli"
        assert not (tmp_path / "acme_cli").exists()
        assert "acme_cli" not in read_state(tmp_path)["enabled"]

    def test_remove_missing_plugin_reports_301(self, tmp_path):
        code, stdout, _stderr = _run(
            "runtime",
            "remove",
            "not_exists",
            "--confirm",
            "not_exists",
            "--dir",
            str(tmp_path),
            "--json",
        )
        assert code == 1
        payload = json.loads(stdout)
        assert payload["ok"] is False
        assert payload["problems"][0]["code"] == "XADM-PKG-301"


@pytest.mark.django_db
def test_runtime_cli_lifecycle_operation_audits_actor(tmp_path):
    from audit.models import OperationLog
    from devtools.models import PackageLifecycleEvent

    _write_runtime_plugin(tmp_path, "acme_cli")
    code, _stdout, stderr = _run(
        "runtime", "enable", "acme_cli", "--dir", str(tmp_path), "--actor", "cli-bot", "--json"
    )
    assert code == 0, stderr
    log = OperationLog.objects.filter(module="plugin:lifecycle", object_pk="acme_cli").latest("created_time")
    assert '"actor": "cli-bot"' in str(log.changes)
    event = PackageLifecycleEvent.objects.filter(package_id="acme_cli", action="enable").first()
    assert event is not None and event.actor == "cli-bot"


class _RemoteHealthResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getcode(self):
        return self.status

    def read(self):
        return self._body


class TestRuntimeHealthRemote:
    def _health_data(self, ok: bool = True) -> dict:
        return {
            "ok": ok,
            "degraded": [],
            "root": "/srv/plugins_runtime",
            "watching": True,
            "watcher": {
                "interval": 1.0,
                "polls": 12,
                "changes": 0,
                "reloads": 0,
                "syncs": 12,
                "failures": 0,
                "watcher_alive": True,
                "watcher_threads": 1,
            },
            "order": ["acme"],
            "counts": {"total": 1, "available": 1, "enabled": 1, "errors": 0},
            "plugins": [],
            "problems": [],
            "manager": {"counts": {"total": 1}},
        }

    def test_url_json_success_unwraps_envelope_and_uses_server_perspective(self, monkeypatch):
        import json
        import urllib.request

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            body = json.dumps({"code": 1000, "detail": "ok", "data": self._health_data()}).encode()
            return _RemoteHealthResponse(body)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_health({"url": "http://127.0.0.1:8896/", "token": "pat-health", "json_output": True})

        assert result.exit_code == 0
        request = captured["request"]
        assert request.full_url == "http://127.0.0.1:8896/api/xadmin/plugins/health"
        assert request.get_header("Authorization") == "Pat pat-health"
        payload = result.payload
        assert payload["ok"] is True
        assert payload["perspective"] == "server"
        assert payload["source_url"] == "http://127.0.0.1:8896"
        assert payload["endpoint"] == "/api/xadmin/plugins/health"
        assert "运行中服务视角" in payload["note"]
        assert payload["counts"]["enabled"] == 1

    def test_url_human_uses_env_token_and_remote_note(self, monkeypatch):
        import json
        import urllib.request

        captured = {}
        monkeypatch.setenv("XADMIN_API_TOKEN", "env-health")

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            body = json.dumps({"code": 1000, "data": self._health_data()}).encode()
            return _RemoteHealthResponse(body)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_health({"url": "http://127.0.0.1:8896"})

        assert result.exit_code == 0
        assert captured["request"].get_header("Authorization") == "Pat env-health"
        text = "\n".join(result.lines)
        assert "[xadmin runtime health] 目录：/srv/plugins_runtime（轮询：是）" in text
        assert "运行中服务视角" in text
        assert "perspective=server" in text
        assert "插件：总数 1，可用 1，启用 1，错误 0" in text

    def test_url_401_returns_439_with_clear_message(self, monkeypatch):
        import io
        import urllib.error
        import urllib.request

        def fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs=None,
                fp=io.BytesIO(b'{"detail":"Unauthorized"}'),
            )

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_health({"url": "http://127.0.0.1:8896", "json_output": True})

        assert result.exit_code == 1
        assert result.payload["ok"] is False
        assert result.payload["perspective"] == "server"
        problem = result.payload["problems"][0]
        assert problem["code"] == "XADM-PKG-439"
        assert "HTTP 401" in problem["message"]
        assert "XADMIN_API_TOKEN" in problem["message"]

    def test_url_connection_refused_returns_439(self, monkeypatch):
        import urllib.error
        import urllib.request

        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_health({"url": "http://127.0.0.1:1"})

        assert result.exit_code == 1
        problem = result.payload["problems"][0]
        assert problem["code"] == "XADM-PKG-439"
        assert "无法连接远端服务" in problem["message"]
        assert result.lines == []

    def test_url_remote_unhealthy_keeps_exit_code_one(self, monkeypatch):
        import json
        import urllib.request

        def fake_urlopen(request, timeout=None):
            payload = self._health_data(ok=False)
            payload["problems"] = [{"code": "XADM-PKG-101", "message": "bad manifest"}]
            return _RemoteHealthResponse(json.dumps({"code": 1000, "data": payload}).encode())

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = run_health({"url": "http://127.0.0.1:8896", "json_output": True})

        assert result.exit_code == 1
        assert result.payload["ok"] is False
        assert result.payload["perspective"] == "server"
        assert any("XADM-PKG-101" in line for line in result.error_lines)

    def test_cli_parser_wires_url_and_token(self, monkeypatch):
        import io
        import json
        import urllib.request

        from django.core.management import call_command

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return _RemoteHealthResponse(json.dumps({"code": 1000, "data": self._health_data()}).encode())

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        out, err = io.StringIO(), io.StringIO()
        code = 0
        try:
            call_command(
                "xadmin",
                "runtime",
                "health",
                "--url",
                "http://127.0.0.1:8896",
                "--token",
                "cli-health",
                "--json",
                stdout=out,
                stderr=err,
            )
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1

        assert code == 0, err.getvalue()
        assert captured["request"].get_header("Authorization") == "Pat cli-health"
        payload = json.loads(out.getvalue())
        assert payload["perspective"] == "server"
        assert payload["source_url"] == "http://127.0.0.1:8896"
