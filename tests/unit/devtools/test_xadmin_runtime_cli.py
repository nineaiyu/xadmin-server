# -*- coding: utf-8 -*-
"""``xadmin runtime ...`` CLI 单测：JSON 协议、stdout 纯净、退出码、启停 / 重载 / 安装升级."""

from __future__ import annotations

import io
import json
import time

from django.core.management import call_command

from devtools.services.plugin_runtime_store import read_state, state_file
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

    def test_health_json_and_human(self, tmp_path):
        _write_runtime_plugin(tmp_path)
        code, stdout, _stderr = _run("runtime", "health", "--dir", str(tmp_path), "--json")
        assert code == 0
        payload = json.loads(stdout)
        assert payload["ok"] is True
        assert payload["watching"] is False
        assert payload["counts"]["total"] == 1
        assert "manager" in payload
        watcher = payload["watcher"]
        assert watcher["interval"] is None
        assert watcher["polls"] == 0 and watcher["failures"] == 0
        assert watcher["watcher_alive"] is False and watcher["watcher_threads"] == 0

        code, stdout, _stderr = _run("runtime", "health", "--dir", str(tmp_path))
        assert code == 0
        assert "[xadmin runtime health]" in stdout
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
