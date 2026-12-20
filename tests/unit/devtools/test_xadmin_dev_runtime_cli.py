# -*- coding: utf-8 -*-
"""``xadmin dev up`` 无宿主最小运行时单测：计划、容器/exec 编排、Docker 不可用与镜像覆盖."""

from __future__ import annotations

import io
import json
import signal
from types import SimpleNamespace

import pytest
from django.core.management import call_command

from devtools.services.xadmin_cli import dev_container, dev_host, dev_runtime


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


def _env_pairs(argv: list[str]) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for index, item in enumerate(argv):
        if item == "-e" and index + 1 < len(argv):
            key, _, value = argv[index + 1].partition("=")
            pairs[key] = value
    return pairs


def _prepare_minimal(monkeypatch, *, docker_ok: bool = True, network: str = "xadmin-server_net") -> None:
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: None)
    monkeypatch.delenv("DJANGO_SETTINGS_MODULE", raising=False)
    monkeypatch.delenv("XADMIN_RUNTIME_IMAGE", raising=False)
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: True)
    monkeypatch.setattr(dev_runtime, "docker_available", lambda: docker_ok)


def _fake_result(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def test_minimal_runtime_dry_run_plans_container_and_exec_commands(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"
    calls = {"command": 0, "spawn": 0, "run": 0}
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: calls.__setitem__("command", 1))
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: calls.__setitem__("spawn", 1))
    monkeypatch.setattr(dev_runtime, "run_command", lambda argv, timeout=None: calls.__setitem__("run", 1))

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--port",
        "18995",
        "--isolated-db",
        "--db-name",
        "xadmin_dev_verify",
        "--dry-run",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    runtime = payload["runtime"]
    expected_image = dev_runtime.resolve_runtime_image({})
    name = dev_container.derive_container_name(root.resolve())
    assert runtime["enabled"] is True
    assert runtime["mode"] == "minimal-runtime"
    assert runtime["image"] == expected_image
    assert runtime["name"] == name
    assert runtime["network"] == "xadmin-server_net"
    argv = runtime["argv"]
    assert argv[:5] == ["docker", "run", "-d", "--name", name]
    assert "--add-host=host.docker.internal:host-gateway" in argv
    assert argv[argv.index("--network") + 1] == "xadmin-server_net"
    assert argv[argv.index("-p") + 1] == "18995:18995"
    assert f"{root.resolve()}:/data/xadmin-workspace" in argv
    assert f"{root.resolve() / 'config.yml'}:/data/xadmin-server/config.yml:ro" in argv
    env = _env_pairs(argv)
    assert env["XADMIN_PLUGIN_RUNTIME_DIR"] == "/data/xadmin-workspace/plugins_runtime"
    assert env["XADMIN_PROCESS_ROLE"] == "web"
    assert env["DEBUG"] == "true"
    assert env["DB_DATABASE"] == "xadmin_dev_verify"
    assert json.loads(env["XADMIN_CONFIG_OVERRIDES"])["DB_DATABASE"] == "xadmin_dev_verify"
    assert argv[-2:] == [expected_image, "sleep"]
    commands = runtime["commands"]
    assert commands["migrate"] == ["docker", "exec", name, "python", "manage.py", "migrate", "--noinput"]
    assert commands["load_init_json"] == ["docker", "exec", name, "python", "manage.py", "load_init_json"]
    assert commands["serve"] == [
        "docker",
        "exec",
        name,
        "python",
        "manage.py",
        "runserver",
        "0.0.0.0:18995",
        "--noreload",
    ]
    assert commands["database"][:4] == ["docker", "exec", name, "python"]
    assert "xadmin_dev_verify" in commands["database"]
    assert [step["name"] for step in payload["steps"]] == [
        "workspace",
        "database",
        "migrate",
        "load_init_json",
        "serve",
    ]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "database": "planned",
        "migrate": "planned",
        "load_init_json": "planned",
        "serve": "planned",
    }
    assert "--runtime-image" in payload["next_steps"][0]
    assert expected_image in payload["next_steps"][0]
    assert calls == {"command": 0, "spawn": 0, "run": 0}
    assert stderr == ""


def test_minimal_runtime_runs_database_steps_and_serves_in_container(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"
    recorded: list[list[str]] = []
    spawned: dict = {}
    cleaned: list[dict] = []
    process = _FakeProcess()
    command_calls: list[str] = []

    inspections = {"count": 0}

    def fake_run(argv, timeout=None):
        recorded.append(list(argv))
        if argv[:2] == ["docker", "inspect"]:
            inspections["count"] += 1
            if inspections["count"] == 1:
                return _fake_result(returncode=1, stderr="No such object")
            return _fake_result(returncode=0, stdout="true\n")
        return _fake_result()

    monkeypatch.setattr(dev_runtime, "run_command", fake_run)
    monkeypatch.setattr(dev_runtime, "cleanup_runtime_container", lambda plan: cleaned.append(plan))
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: command_calls.append(command))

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
        "--isolated-db",
        "--db-name",
        "xadmin_dev_verify",
        "--with-demo",
        "--json",
    )

    assert code == 0, stderr
    assert command_calls == []
    name = dev_container.derive_container_name(root.resolve())
    assert recorded[0] == ["docker", "inspect", "-f", "{{.State.Running}}", name]
    assert recorded[1][:4] == ["docker", "run", "-d", "--name"]
    assert recorded[1][-1] == "sleep"
    assert recorded[2] == ["docker", "inspect", "-f", "{{.State.Running}}", name]
    exec_commands = recorded[3:]
    assert [item[:5] for item in exec_commands] == [
        ["docker", "exec", name, "python", "-c"],
        ["docker", "exec", name, "python", "manage.py"],
        ["docker", "exec", name, "python", "manage.py"],
        ["docker", "exec", name, "python", "manage.py"],
    ]
    assert "xadmin_dev_verify" in exec_commands[0]
    assert exec_commands[1][-2:] == ["migrate", "--noinput"]
    assert exec_commands[2][-1] == "load_init_json"
    assert exec_commands[3][-1] == "seed_demo_all"
    assert spawned["command"] == [
        "docker",
        "exec",
        name,
        "python",
        "manage.py",
        "runserver",
        "0.0.0.0:8896",
        "--noreload",
    ]
    assert spawned["cwd"] == str(root.resolve())
    assert len(cleaned) == 1
    assert cleaned[0]["name"] == name
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["serving"] is True
    assert payload["url"] == "http://127.0.0.1:8896/"
    assert payload["demo_account"] == "admin/admin123"
    assert payload["database"] == "xadmin_dev_verify"
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "database": "ok",
        "migrate": "ok",
        "load_init_json": "ok",
        "seed_demo_all": "ok",
        "serve": "running",
    }


def test_minimal_runtime_reuses_running_container(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"
    recorded: list[list[str]] = []
    cleaned: list[dict] = []

    def fake_run(argv, timeout=None):
        recorded.append(list(argv))
        if argv[:2] == ["docker", "inspect"]:
            return _fake_result(returncode=0, stdout="true\n")
        return _fake_result()

    monkeypatch.setattr(dev_runtime, "run_command", fake_run)
    monkeypatch.setattr(dev_runtime, "cleanup_runtime_container", lambda plan: cleaned.append(plan))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--json")

    assert code == 0, stderr
    assert all(item[:2] != ["docker", "run"] for item in recorded)
    assert len(cleaned) == 1
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["prepared"] is True
    assert payload["next_command"].startswith("xadmin dev up ")
    assert "--runtime-image" in payload["next_command"]
    assert payload["runtime"]["image"] in payload["next_command"]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "ok",
        "load_init_json": "ok",
        "serve": "skipped",
    }


def test_minimal_runtime_docker_unavailable_reports_problem(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch, docker_ok=False)
    root = tmp_path / "ws"
    spawned: list[list[str]] = []
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: spawned.append(command))
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-433"
    message = payload["problems"][0]["message"]
    assert "Docker" in message
    assert "OrbStack" in message
    assert "--host-repo" in message
    assert "DJANGO_SETTINGS_MODULE" in message
    assert spawned == []
    assert payload["runtime"]["enabled"] is True
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "error",
        "load_init_json": "skipped",
        "serve": "skipped",
    }
    assert "XADM-PKG-433" in stderr


def test_minimal_runtime_image_override_and_env_fallback(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    assert dev_runtime.resolve_runtime_image({"runtime_image": "custom/runtime:1.2"}, {}) == "custom/runtime:1.2"
    assert dev_runtime.resolve_runtime_image({}, {"XADMIN_RUNTIME_IMAGE": "env/runtime:9"}) == "env/runtime:9"
    default_image = dev_runtime.resolve_runtime_image({}, {})
    assert default_image.startswith("nineaiyu/xadmin-server:")
    assert default_image == dev_container.default_container_image()

    root = tmp_path / "ws"
    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--runtime-image",
        "custom/runtime:1.2",
        "--container-network",
        "custom-net",
        "--dry-run",
        "--json",
    )

    assert code == 0, stderr
    runtime = json.loads(stdout)["runtime"]
    assert runtime["image"] == "custom/runtime:1.2"
    assert runtime["network"] == "custom-net"
    assert runtime["argv"][-2:] == ["custom/runtime:1.2", "sleep"]
    assert runtime["argv"][runtime["argv"].index("--network") + 1] == "custom-net"


def test_minimal_runtime_container_start_failure_reports_problem(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"
    cleaned: list[dict] = []

    def fake_run(argv, timeout=None):
        if argv[:2] == ["docker", "inspect"]:
            return _fake_result(returncode=1, stderr="No such object")
        return _fake_result(returncode=1, stderr="Cannot connect to the Docker daemon")

    monkeypatch.setattr(dev_runtime, "run_command", fake_run)
    monkeypatch.setattr(dev_runtime, "cleanup_runtime_container", lambda plan: cleaned.append(plan))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    problem = payload["problems"][0]
    assert problem["code"] == "XADM-PKG-434"
    assert "启动最小运行时容器失败" in problem["message"]
    assert "Cannot connect to the Docker daemon" in problem["message"]
    assert "Docker / OrbStack" in problem["message"]
    assert len(cleaned) == 1
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "error",
        "load_init_json": "skipped",
        "serve": "skipped",
    }
    assert "XADM-PKG-434" in stderr


def test_minimal_runtime_container_exit_reports_detail_and_cleans(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"
    cleaned: list[dict] = []
    inspections = {"count": 0}

    def fake_run(argv, timeout=None):
        if argv[:2] == ["docker", "inspect"]:
            inspections["count"] += 1
            if inspections["count"] == 1:
                return _fake_result(returncode=1, stderr="No such object")
            if "{{.State.Status}}" in " ".join(argv):
                return _fake_result(returncode=0, stdout="exited (exit 127)\n")
            return _fake_result(returncode=0, stdout="false\n")
        if argv[:2] == ["docker", "run"]:
            return _fake_result(returncode=0, stdout="abc123\n")
        if argv[:2] == ["docker", "logs"]:
            return _fake_result(returncode=0, stdout="/bin/bash: entrypoint.sh: No such file or directory\n")
        return _fake_result()

    monkeypatch.setattr(dev_runtime, "run_command", fake_run)
    monkeypatch.setattr(dev_runtime, "cleanup_runtime_container", lambda plan: cleaned.append(plan))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--json")

    assert code == 1
    payload = json.loads(stdout)
    problem = payload["problems"][0]
    assert problem["code"] == "XADM-PKG-434"
    assert "容器启动后未保持运行" in problem["message"]
    assert "entrypoint.sh" in problem["message"]
    assert len(cleaned) == 1
    assert "XADM-PKG-434" in stderr


def test_minimal_runtime_exec_failure_skips_following_steps(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"
    cleaned: list[dict] = []
    inspections = {"count": 0}

    def fake_run(argv, timeout=None):
        if argv[:2] == ["docker", "inspect"]:
            inspections["count"] += 1
            if inspections["count"] == 1:
                return _fake_result(returncode=1, stderr="No such object")
            return _fake_result(returncode=0, stdout="true\n")
        if "migrate" in argv:
            return _fake_result(returncode=1, stderr="migration failed")
        return _fake_result()

    monkeypatch.setattr(dev_runtime, "run_command", fake_run)
    monkeypatch.setattr(dev_runtime, "cleanup_runtime_container", lambda plan: cleaned.append(plan))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--with-demo", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    problem = payload["problems"][0]
    assert problem["code"] == "XADM-PKG-435"
    assert "migrate" in problem["message"]
    assert "migration failed" in problem["message"]
    assert len(cleaned) == 1
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "migrate": "error",
        "load_init_json": "skipped",
        "seed_demo_all": "skipped",
        "serve": "skipped",
    }


def test_minimal_runtime_detection_and_host_repo_resolution(tmp_path, monkeypatch):
    manage_py = tmp_path / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    assert dev_runtime.should_use_minimal_runtime(None, {}) is True
    assert (
        dev_runtime.should_use_minimal_runtime(None, {"DJANGO_SETTINGS_MODULE": "xadmin_cli.minimal_settings"}) is True
    )
    assert dev_runtime.should_use_minimal_runtime(None, {"DJANGO_SETTINGS_MODULE": "server.settings"}) is False
    assert dev_runtime.should_use_minimal_runtime(manage_py, {}) is False

    resolved, error = dev_runtime.resolve_host_manage_py({"host_repo": str(tmp_path)})
    assert resolved == manage_py
    assert error == ""
    resolved, error = dev_runtime.resolve_host_manage_py({"host_repo": str(manage_py)})
    assert resolved == manage_py
    assert error == ""
    resolved, error = dev_runtime.resolve_host_manage_py({"host_repo": str(tmp_path / "absent")})
    assert resolved is None
    assert "manage.py" in error

    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: None)
    monkeypatch.setattr(dev_runtime, "docker_available", lambda: False)
    code, stdout, stderr = _run(
        "dev", "up", "--dir", str(tmp_path / "ws"), "--host-repo", str(tmp_path / "absent"), "--dry-run", "--json"
    )
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-432"
    assert "manage.py" in payload["problems"][0]["message"]
    assert "XADM-PKG-432" in stderr


def test_minimal_runtime_no_serve_dry_run_omits_port_publish(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    root = tmp_path / "ws"

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    argv = payload["runtime"]["argv"]
    assert "-p" not in argv
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses["serve"] == "skipped"


def test_minimal_runtime_passes_connection_env_without_values_in_argv(tmp_path, monkeypatch):
    _prepare_minimal(monkeypatch)
    for key in dev_runtime.RUNTIME_PASS_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DB_PASSWORD", "secret-db-pass")
    monkeypatch.setenv("REDIS_PASSWORD", "secret-redis-pass")
    root = tmp_path / "ws"

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--dry-run", "--json")

    assert code == 0, stderr
    runtime = json.loads(stdout)["runtime"]
    assert runtime["pass_env"] == ["DB_PASSWORD", "REDIS_PASSWORD"]
    argv = runtime["argv"]
    assert argv[argv.index("DB_PASSWORD") - 1] == "-e"
    assert argv[argv.index("REDIS_PASSWORD") - 1] == "-e"
    assert all("secret-" not in item for item in argv)


def test_terminate_as_interrupt_converts_sigterm_and_restores():
    previous = signal.getsignal(signal.SIGTERM)

    with dev_container.terminate_as_interrupt():
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGTERM, None)

    assert signal.getsignal(signal.SIGTERM) is previous


def test_host_mode_still_wins_when_manage_py_exists(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    manage_py = repo / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    root = tmp_path / "ws"
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_runtime, "docker_available", lambda: False)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert "runtime" not in payload
    assert "python manage.py xadmin dev up" in payload["next_steps"][0]
