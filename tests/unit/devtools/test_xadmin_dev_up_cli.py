# -*- coding: utf-8 -*-
"""``xadmin dev up`` CLI 单测：dry-run 计划、--no-serve 初始化顺序与失败路径、宿主启动分支."""

from __future__ import annotations

import io
import json
import sys

from django.core.management import call_command

from devtools.services.xadmin_cli import dev_host


def _run(*args: str):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    try:
        call_command("xadmin", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class _FakeProcess:
    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return self.exit_code


def test_dev_up_dry_run_json_plans_steps_and_generates_workspace(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls = {"command": 0, "spawn": 0}

    def fake_command(command, **options):
        calls["command"] += 1

    def fake_spawn(command, *, env, cwd):
        calls["spawn"] += 1

    monkeypatch.setattr(dev_host, "call_management_command", fake_command)
    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["root"] == str(root.resolve())
    assert payload["preset"] == "core"
    assert payload["port"] == 8896
    assert payload["host"] == "0.0.0.0"
    assert payload["with_demo"] is False
    assert payload["warnings"]
    assert any("--isolated-db" in item and "当前数据库" in item for item in payload["warnings"])
    assert [step["name"] for step in payload["steps"]] == ["workspace", "migrate", "load_init_json", "serve"]
    assert payload["steps"][0]["status"] == "created"
    assert all(step["status"] == "planned" for step in payload["steps"][1:])
    assert any("xadmin dev up" in step for step in payload["next_steps"])
    assert calls == {"command": 0, "spawn": 0}
    assert stderr == ""
    assert (root / "config.yml").is_file()
    assert (root / "plugins").is_dir()
    assert (root / "plugins_runtime").is_dir()


def test_dev_up_dry_run_keeps_existing_files_and_honors_flags(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "config.yml").write_text("# custom\n", encoding="utf-8")

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--dry-run",
        "--with-demo",
        "--no-serve",
        "--port",
        "9001",
        "--host",
        "127.0.0.1",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["port"] == 9001
    assert payload["host"] == "127.0.0.1"
    assert payload["with_demo"] is True
    assert [step["name"] for step in payload["steps"]] == [
        "workspace",
        "migrate",
        "load_init_json",
        "seed_demo_all",
        "serve",
    ]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "planned",
        "load_init_json": "planned",
        "seed_demo_all": "planned",
        "serve": "skipped",
    }
    assert (root / "config.yml").read_text(encoding="utf-8") == "# custom\n"
    assert (root / "README.md").is_file()
    assert (root / "plugins" / ".gitkeep").is_file()
    assert (root / "plugins_runtime" / ".gitkeep").is_file()


def test_dev_up_dry_run_marks_existing_workspace(tmp_path):
    root = tmp_path / "ws"
    code, _, stderr = _run("dev", "init", "--dir", str(root), "--json")
    assert code == 0, stderr

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["steps"][0]["status"] == "existing"


def test_dev_up_workspace_path_is_file_returns_one(tmp_path):
    root = tmp_path / "notdir"
    root.write_text("x", encoding="utf-8")

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--dry-run", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-429"
    assert "XADM-PKG-429" in stderr


def test_dev_up_no_serve_with_demo_runs_commands_in_order(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[tuple[str, dict]] = []
    spawn_calls: list[list[str]] = []
    monkeypatch.setattr(
        dev_host, "call_management_command", lambda command, **options: calls.append((command, options))
    )
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: spawn_calls.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--with-demo", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert calls == [("migrate", {"interactive": False}), ("load_init_json", {}), ("seed_demo_all", {})]
    assert spawn_calls == []
    assert payload["ok"] is True
    assert payload["prepared"] is True
    assert payload["demo_account"] == "admin/admin123"
    assert "xadmin dev up" in payload["next_command"]
    assert str(root.resolve()) in payload["next_command"]
    assert payload["next_command"].endswith("--with-demo")
    assert payload["next_steps"]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "ok",
        "load_init_json": "ok",
        "seed_demo_all": "ok",
        "serve": "skipped",
    }
    assert stderr == ""


def test_dev_up_no_serve_without_demo_skips_seed_demo_all(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[str] = []
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: calls.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert calls == ["migrate", "load_init_json"]
    assert payload["ok"] is True
    assert payload["prepared"] is True
    assert "demo_account" not in payload
    assert [step["name"] for step in payload["steps"]] == ["workspace", "migrate", "load_init_json", "serve"]


def test_dev_up_step_failure_returns_one_and_skips_following_steps(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[str] = []

    def fake_command(command, **options):
        calls.append(command)
        if command == "load_init_json":
            raise RuntimeError("boom")

    monkeypatch.setattr(dev_host, "call_management_command", fake_command)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--with-demo", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-435"
    assert "boom" in payload["problems"][0]["message"]
    assert calls == ["migrate", "load_init_json"]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "ok",
        "load_init_json": "error",
        "seed_demo_all": "skipped",
        "serve": "skipped",
    }
    assert "XADM-PKG-435" in stderr


def test_dev_up_serve_spawns_host_with_env_and_terminates_on_interrupt(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = tmp_path / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    calls: list[str] = []
    spawned: dict = {}
    process = _FakeProcess()
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: calls.append(command))
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)

    def fake_spawn(command, *, env, cwd):
        spawned.update({"command": command, "env": env, "cwd": cwd})
        return process

    def fake_wait(proc):
        raise KeyboardInterrupt

    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)
    monkeypatch.setattr(dev_host, "wait_process", fake_wait)

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--host",
        "127.0.0.1",
        "--port",
        "9001",
        "--with-demo",
        "--json",
    )

    assert code == 0, stderr
    assert calls == ["migrate", "load_init_json", "seed_demo_all"]
    assert process.terminated is True
    command = spawned["command"]
    assert command[0] == sys.executable
    assert command[1:] == [str(manage_py), "runserver", "127.0.0.1:9001", "--noreload"]
    assert spawned["env"]["XADMIN_PLUGIN_RUNTIME_DIR"] == str(root.resolve() / "plugins_runtime")
    assert spawned["env"]["XADMIN_PROCESS_ROLE"] == "web"
    assert spawned["cwd"] == str(manage_py.parent)
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["serving"] is True
    assert payload["url"] == "http://127.0.0.1:9001/"
    assert payload["demo_account"] == "admin/admin123"
    assert payload["next_steps"]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses["serve"] == "running"
    assert stderr == ""


def test_dev_up_serve_human_output_and_clean_exit(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = tmp_path / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    process = _FakeProcess(exit_code=0)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: process)
    monkeypatch.setattr(dev_host, "wait_process", lambda proc: 0)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--with-demo")

    assert code == 0, stderr
    assert "[xadmin dev up]" in stdout
    assert "宿主地址：http://127.0.0.1:8896/" in stdout
    assert "演示账号：admin/admin123" in stdout
    assert "按 Ctrl+C 停止宿主" in stdout
    assert stderr == ""


def test_dev_up_serve_nonzero_exit_returns_one(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = tmp_path / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    process = _FakeProcess(exit_code=2)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: process)
    monkeypatch.setattr(dev_host, "wait_process", lambda proc: 2)

    code, _stdout, stderr = _run("dev", "up", "--dir", str(root), "--json")

    assert code == 1
    assert "宿主进程退出码 2" in stderr


def test_dev_up_serve_missing_manage_py_reports_problem(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    spawn_calls: list[list[str]] = []
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: None)
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: spawn_calls.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-432"
    assert "manage.py" in payload["problems"][0]["message"]
    assert "runserver" in payload["problems"][0]["message"]
    assert spawn_calls == []
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses["serve"] == "error"
    assert "XADM-PKG-432" in stderr


def test_dev_up_no_serve_human_output(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--with-demo")

    assert code == 0, stderr
    assert "[xadmin dev up]" in stdout
    assert "migrate：ok" in stdout
    assert "初始化完成" in stdout
    assert "警告：未指定 --isolated-db" in stdout
    assert "演示账号：admin/admin123" in stdout
    assert "下一步启动：" in stdout
    assert "下一步：" in stdout
    assert stderr == ""
