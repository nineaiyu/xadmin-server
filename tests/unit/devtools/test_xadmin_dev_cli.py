# -*- coding: utf-8 -*-
"""``xadmin dev <plugin_dir>`` CLI 单测：--once 成功 / 失败、JSON 协议、监听热重载与清理."""

from __future__ import annotations

import io
import json
import sys
import threading

from django.core.management import call_command

from common.core.events import list_event_handlers
from common.core.plugin.extension_points import get_extension_registry
from devtools.services.xadmin_cli import dev as dev_cli
from tests.unit.devtools._plugin_runtime_helpers import (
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


def _assert_clean_after_dev():
    assert not any(name.startswith("_xadmin_runtime_plugin_") for name in sys.modules)
    assert get_extension_registry().list_contributions("core.search.provider") == []
    assert list_event_handlers("core.plugin.lifecycle") == ()


def test_dev_once_json_success_outputs_single_json_and_cleans_up(tmp_path):
    plugin_dir = write_plugin(tmp_path, "dev_p", source=plugin_source("v1", search=True))

    code, stdout, stderr = _run("dev", str(plugin_dir), "--once", "--json")

    assert code == 0, stderr
    assert stdout.strip().startswith("{") and stdout.strip().endswith("}")
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["plugin_dir"] == str(plugin_dir)
    assert payload["package_id"] == "dev_p"
    assert payload["state"] == "enabled"
    assert payload["enabled"] is True
    assert payload["services"]["count"] >= 1
    assert payload["registered"]["services"] >= 1
    assert payload["extensions"][0]["point_id"] == "core.search.provider"
    assert payload["extensions"][0]["contribution_id"] == "dev_p.search"
    assert "health" in payload
    assert payload["problems"] == []
    _assert_clean_after_dev()


def test_dev_once_human_success(tmp_path):
    plugin_dir = write_plugin(tmp_path, "dev_p", source=plugin_source("v1"))
    code, stdout, _stderr = _run("dev", str(plugin_dir), "--once")
    assert code == 0
    assert "[xadmin dev] dev_p" in stdout
    assert "状态：enabled" in stdout
    assert "启用：是" in stdout
    _assert_clean_after_dev()


def test_dev_once_invalid_manifest_exit_one_with_json_and_stderr(tmp_path):
    plugin_dir = tmp_path / "bad_plugin"
    plugin_dir.mkdir()
    (plugin_dir / "xadmin.json").write_text("{not json", encoding="utf-8")

    code, stdout, stderr = _run("dev", str(plugin_dir), "--once", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["state"] == "invalid"
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert "XADM-PKG-101" in stderr
    _assert_clean_after_dev()


def test_dev_once_missing_manifest_exit_one(tmp_path):
    missing = tmp_path / "no_plugin"
    missing.mkdir()
    code, stdout, stderr = _run("dev", str(missing), "--once", "--json")
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-101"
    assert "XADM-PKG-101" in stderr


def test_dev_once_load_failure_reports_failed_state(tmp_path):
    plugin_dir = write_plugin(tmp_path, "dev_bad", source=plugin_source(raise_in="on_enable"))

    code, stdout, stderr = _run("dev", str(plugin_dir), "--once", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["state"] == "failed"
    assert payload["problems"]
    assert "XADM-PKG-409" in stderr or "XADM-PKG-409" in json.dumps(payload["problems"])
    _assert_clean_after_dev()


def test_dev_watch_jsonl_reloads_on_change_and_stops_on_keyboard_interrupt(tmp_path, monkeypatch):
    plugin_dir = write_plugin(tmp_path, "dev_watch", source=plugin_source("watch-v1", search=True))
    calls = {"count": 0}

    def fake_sleep(interval: float) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            (plugin_dir / "plugin.py").write_text(plugin_source("watch-v2-changed", search=True), encoding="utf-8")
            return
        raise KeyboardInterrupt

    monkeypatch.setattr(dev_cli, "sleep_interval", fake_sleep)
    out, err = io.StringIO(), io.StringIO()

    exit_code = dev_cli.run_dev_command(
        {"plugin_dir": str(plugin_dir), "once": False, "json_output": True, "interval": 0.01},
        stdout=out,
        stderr=err,
    )

    assert exit_code == 0
    lines = [line for line in out.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2
    events = [json.loads(line) for line in lines]
    assert [item["event"] for item in events] == ["initial", "reload"]
    assert all(item["ok"] is True for item in events)
    assert all(item["state"] == "enabled" for item in events)
    assert calls["count"] == 2
    _assert_clean_after_dev()
    assert not any(
        thread.name == "xadmin-plugin-runtime-watcher" and thread.is_alive() for thread in threading.enumerate()
    )


def test_dev_init_json_creates_workspace(tmp_path):
    root = tmp_path / "workspace"

    code, stdout, stderr = _run("dev", "init", "--dir", str(root), "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["root"] == str(root.resolve())
    assert payload["preset"] == "core"
    assert payload["files"] == ["config.yml", "README.md", "plugins/.gitkeep", "plugins_runtime/.gitkeep"]
    assert payload["next_steps"]
    config = (root / "config.yml").read_text(encoding="utf-8")
    assert "MODULE_PRESET: core" in config
    assert "XADMIN_APPS: []" in config
    assert f"XADMIN_PLUGIN_RUNTIME_DIR: {root.resolve() / 'plugins_runtime'}" in config
    assert "XADMIN_PLUGIN_RUNTIME_STATE_BACKEND: file" in config
    assert (root / "plugins" / ".gitkeep").exists()
    assert (root / "plugins_runtime" / ".gitkeep").exists()
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "xadmin dev" in readme
    assert "plugins/" in readme


def test_dev_init_non_empty_dir_fails_without_force_and_keeps_files(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    existing = root / "config.yml"
    existing.write_text("# user content\n", encoding="utf-8")
    extra = root / "keep.txt"
    extra.write_text("keep", encoding="utf-8")

    code, stdout, stderr = _run("dev", "init", "--dir", str(root), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["root"] == str(root.resolve())
    assert payload["problems"][0]["code"] == "XADM-PKG-409"
    assert "XADM-PKG-409" in stderr
    assert existing.read_text(encoding="utf-8") == "# user content\n"
    assert not (root / "plugins").exists()
    assert extra.exists()

    code, stdout, stderr = _run("dev", "init", "--dir", str(root))
    assert code == 1
    assert stdout == ""
    assert "XADM-PKG-409" in stderr


def test_dev_init_force_overwrites_generated_files_and_preserves_others(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "config.yml").write_text("# stale\n", encoding="utf-8")
    keep = root / "notes.txt"
    keep.write_text("keep", encoding="utf-8")

    code, stdout, stderr = _run("dev", "init", "--dir", str(root), "--preset", "standard", "--force", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["preset"] == "standard"
    assert "MODULE_PRESET: standard" in (root / "config.yml").read_text(encoding="utf-8")
    assert keep.read_text(encoding="utf-8") == "keep"

    code, stdout, stderr = _run("dev", "init", "--dir", str(root), "--force", "--json")
    assert code == 0, stderr
    assert json.loads(stdout)["preset"] == "core"


def test_dev_init_human_output(tmp_path):
    root = tmp_path / "workspace"

    code, stdout, stderr = _run("dev", "init", "--dir", str(root))

    assert code == 0, stderr
    assert "[xadmin dev init]" in stdout
    assert "MODULE_PRESET=core" in stdout
    assert "下一步：" in stdout
    assert stderr == ""


def test_dev_watch_human_output_and_no_change_cycle(tmp_path, monkeypatch):
    plugin_dir = write_plugin(tmp_path, "dev_watch", source=plugin_source("v1"))
    calls = {"count": 0}

    def fake_sleep(interval: float) -> None:
        calls["count"] += 1
        if calls["count"] >= 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(dev_cli, "sleep_interval", fake_sleep)
    out, err = io.StringIO(), io.StringIO()
    exit_code = dev_cli.run_dev_command(
        {"plugin_dir": str(plugin_dir), "once": False, "json_output": False, "interval": 0.01},
        stdout=out,
        stderr=err,
    )
    assert exit_code == 0
    assert "--- initial ---" in out.getvalue()
    assert "reload" not in out.getvalue()
    assert calls["count"] == 2
    _assert_clean_after_dev()
