# -*- coding: utf-8 -*-
"""``xadmin dev up --container`` 与 ``xadmin dev clean`` 单测."""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import call_command

from devtools.services.xadmin_cli import dev_container, dev_host, dev_host_db, dev_runtime
from devtools.services.xadmin_cli.dev_container import default_container_image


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


def _stub_manage_py(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    manage_py = repo / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    return manage_py


def _env_pairs(argv: list[str]) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for index, item in enumerate(argv):
        if item == "-e" and index + 1 < len(argv):
            key, _, value = argv[index + 1].partition("=")
            pairs[key] = value
    return pairs


def test_dev_up_container_dry_run_plans_argv_mounts_env_network(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    calls = {"ensure": 0, "command": 0, "spawn": 0}
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: True)
    monkeypatch.setattr(dev_host, "ensure_isolated_database", lambda name: calls.__setitem__("ensure", 1))
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: calls.__setitem__("command", 1))
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: calls.__setitem__("spawn", 1))

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--port",
        "18995",
        "--container",
        "--isolated-db",
        "--db-name",
        "xadmin_dev_verify",
        "--dry-run",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    container = payload["container"]
    assert container["enabled"] is True
    expected_image = default_container_image()
    assert expected_image == dev_runtime.resolve_runtime_image({})
    assert expected_image.startswith("nineaiyu/xadmin-server:")
    assert container["image"] == expected_image
    assert container["name"] == f"xadmin-dev-{dev_host.derive_db_name(root.resolve())[-8:]}"
    assert container["network"] == "xadmin-server_net"
    argv = container["argv"]
    assert argv[:5] == ["docker", "run", "--rm", "--name", container["name"]]
    assert "--add-host=host.docker.internal:host-gateway" in argv
    network_index = argv.index("--network")
    assert argv[network_index + 1] == "xadmin-server_net"
    port_index = argv.index("-p")
    assert argv[port_index + 1] == "18995:18995"
    assert f"{manage_py.parent}:/data/xadmin-server" in argv
    assert f"{root.resolve()}:/data/xadmin-workspace" in argv
    env = _env_pairs(argv)
    assert env["XADMIN_PLUGIN_RUNTIME_DIR"] == "/data/xadmin-workspace/plugins_runtime"
    assert env["XADMIN_PROCESS_ROLE"] == "web"
    assert env["DB_DATABASE"] == "xadmin_dev_verify"
    assert json.loads(env["XADMIN_CONFIG_OVERRIDES"])["DB_DATABASE"] == "xadmin_dev_verify"
    assert argv[-4:] == [expected_image, "runserver", "0.0.0.0:18995", "--noreload"]
    assert payload["command"] == argv
    assert payload["url"] == "http://127.0.0.1:18995/"
    assert "--container" in payload["next_steps"][0]
    assert calls == {"ensure": 0, "command": 0, "spawn": 0}
    assert stderr == ""


def test_dev_up_container_dry_run_omits_network_when_not_detected(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    container = payload["container"]
    assert container["network"] == ""
    assert "--network" not in container["argv"]
    assert "DB_DATABASE" not in _env_pairs(container["argv"])


def test_dev_up_container_dry_run_passes_explicit_network_and_image(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    probes: list[str] = []
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: probes.append(name) or False)

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--container",
        "--container-network",
        "none",
        "--container-image",
        "custom/image:dev",
        "--container-name",
        "my-dev-host",
        "--dry-run",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    container = payload["container"]
    assert probes == []
    assert container["network"] == "none"
    assert container["image"] == "custom/image:dev"
    assert container["name"] == "my-dev-host"
    argv = container["argv"]
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[-4:] == ["custom/image:dev", "runserver", "0.0.0.0:8896", "--noreload"]


def test_dev_up_container_dry_run_merges_host_config_overrides(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    monkeypatch.setenv("XADMIN_CONFIG_OVERRIDES", '{"FEATURE_FLAG": "on"}')
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--isolated-db", "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    env = _env_pairs(payload["container"]["argv"])
    overrides = json.loads(env["XADMIN_CONFIG_OVERRIDES"])
    assert overrides["FEATURE_FLAG"] == "on"
    assert overrides["DB_DATABASE"] == payload["database"]


def test_dev_up_container_serve_spawns_docker_and_stops_on_interrupt(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    db_name = "xadmin_dev_verify"
    process = _FakeProcess()
    spawned: dict = {}
    stops: list[str] = []
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "ensure_isolated_database", lambda name: None)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: True)
    monkeypatch.setattr(dev_container, "stop_container", lambda name: stops.append(name))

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
        "--port",
        "18995",
        "--container",
        "--isolated-db",
        "--db-name",
        db_name,
        "--json",
    )

    assert code == 0, stderr
    command = spawned["command"]
    assert command[0] == "docker"
    assert command[1:3] == ["run", "--rm"]
    assert "18995:18995" in command
    assert command[-4:] == [default_container_image(), "runserver", "0.0.0.0:18995", "--noreload"]
    assert spawned["cwd"] == str(manage_py.parent)
    assert process.terminated is False
    name = f"xadmin-dev-{dev_host.derive_db_name(root.resolve())[-8:]}"
    assert stops == [name]
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["serving"] is True
    assert payload["url"] == "http://127.0.0.1:18995/"
    assert payload["container"]["name"] == name
    assert payload["container"]["image"] == default_container_image()
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses["serve"] == "running"


def test_dev_up_container_no_serve_does_not_spawn(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    spawned: list[list[str]] = []
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: spawned.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--no-serve", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert spawned == []
    assert payload["ok"] is True
    assert payload["prepared"] is True
    assert payload["container"]["enabled"] is True
    assert "--container" in payload["next_command"]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses["serve"] == "skipped"


def test_dev_up_container_missing_docker_cli_returns_structured_problem(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)

    def fake_spawn(command, *, env, cwd):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-433"
    assert "docker CLI" in payload["problems"][0]["message"]
    assert "DOCKER_HOST" in payload["problems"][0]["message"]
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses["serve"] == "error"
    assert "XADM-PKG-433" in stderr


def test_dev_up_container_start_failure_returns_structured_problem(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)

    def fake_spawn(command, *, env, cwd):
        raise OSError("boom")

    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-434"
    assert "启动容器失败" in payload["problems"][0]["message"]
    assert "DOCKER_HOST" in payload["problems"][0]["message"]
    assert "XADM-PKG-434" in stderr


def test_dev_up_container_nonzero_exit_returns_one(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = _stub_manage_py(tmp_path)
    process = _FakeProcess(exit_code=2)
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: process)
    monkeypatch.setattr(dev_host, "wait_process", lambda proc: 2)

    code, _stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--json")

    assert code == 1
    assert "容器进程退出码 2" in stderr
    assert "XADM-PKG-436" in stderr


def test_dev_up_container_missing_manage_py_reports_problem(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    spawned: list[list[str]] = []
    monkeypatch.delenv("XADMIN_CONFIG_OVERRIDES", raising=False)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: None)
    monkeypatch.setattr(dev_container, "docker_network_exists", lambda name: False)
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: spawned.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--container", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-432"
    assert "manage.py" in payload["problems"][0]["message"]
    assert spawned == []
    assert "XADM-PKG-432" in stderr


def test_dev_clean_requires_matching_confirm(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        dev_host_db,
        "drop_isolated_database",
        lambda name, *, dry_run=False: calls.append((name, dry_run)) or dev_host_db.DropResult(),
    )

    code, stdout, stderr = _run("dev", "clean", "--dir", str(root), "--json")

    expected = dev_host_db.derive_db_name(root.resolve())
    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["database"] == expected
    assert payload["problems"][0]["code"] == "XADM-PKG-407"
    assert calls == []
    assert "XADM-PKG-407" in stderr

    code, stdout, stderr = _run("dev", "clean", "--dir", str(root), "--confirm", "wrong", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["problems"][0]["code"] == "XADM-PKG-407"
    assert calls == []
    assert "XADM-PKG-407" in stderr


def test_dev_clean_dry_run_reports_would_drop_without_deleting(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[tuple[str, bool]] = []

    def fake_drop(name, *, dry_run=False):
        calls.append((name, dry_run))
        return dev_host_db.DropResult(dropped=False, exists=True)

    monkeypatch.setattr(dev_host_db, "drop_isolated_database", fake_drop)

    code, stdout, stderr = _run("dev", "clean", "--dir", str(root), "--dry-run", "--json")

    expected = dev_host_db.derive_db_name(root.resolve())
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["database"] == expected
    assert payload["would_drop"] is True
    assert payload["exists"] is True
    assert payload["dropped"] is False
    assert calls == [(expected, True)]
    assert stderr == ""


def test_dev_clean_drops_with_matching_confirm(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[tuple[str, bool]] = []

    def fake_drop(name, *, dry_run=False):
        calls.append((name, dry_run))
        return dev_host_db.DropResult(dropped=True, exists=True)

    monkeypatch.setattr(dev_host_db, "drop_isolated_database", fake_drop)

    code, stdout, stderr = _run(
        "dev", "clean", "--dir", str(root), "--db-name", "xadmin_dev_custom", "--confirm", "xadmin_dev_custom", "--json"
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["database"] == "xadmin_dev_custom"
    assert payload["dropped"] is True
    assert payload["exists"] is True
    assert calls == [("xadmin_dev_custom", False)]
    assert stderr == ""


def test_dev_clean_missing_database_is_idempotent_success(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(
        dev_host_db,
        "drop_isolated_database",
        lambda name, *, dry_run=False: dev_host_db.DropResult(dropped=False, exists=False),
    )

    code, stdout, stderr = _run(
        "dev", "clean", "--dir", str(root), "--db-name", "xadmin_dev_verify", "--confirm", "xadmin_dev_verify", "--json"
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["database"] == "xadmin_dev_verify"
    assert payload["dropped"] is False
    assert payload["exists"] is False


def test_dev_clean_human_output_and_idempotent(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(
        dev_host_db,
        "drop_isolated_database",
        lambda name, *, dry_run=False: dev_host_db.DropResult(dropped=False, exists=False),
    )

    code, stdout, stderr = _run(
        "dev", "clean", "--dir", str(root), "--db-name", "xadmin_dev_verify", "--confirm", "xadmin_dev_verify"
    )

    assert code == 0, stderr
    assert "[xadmin dev clean] 数据库：xadmin_dev_verify" in stdout
    assert "数据库不存在" in stdout
    assert stderr == ""


def test_dev_clean_drop_error_returns_problem(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(
        dev_host_db,
        "drop_isolated_database",
        lambda name, *, dry_run=False: dev_host_db.DropResult(error="删除独立开发库 xadmin_dev_verify 失败：boom"),
    )

    code, stdout, stderr = _run(
        "dev", "clean", "--dir", str(root), "--db-name", "xadmin_dev_verify", "--confirm", "xadmin_dev_verify", "--json"
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["database"] == "xadmin_dev_verify"
    assert payload["problems"][0]["code"] == "XADM-PKG-431"
    assert "boom" in payload["problems"][0]["message"]
    assert "XADM-PKG-431" in stderr


def test_dev_clean_invalid_db_name_rejected(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls: list[str] = []
    monkeypatch.setattr(
        dev_host_db,
        "drop_isolated_database",
        lambda name, *, dry_run=False: calls.append(name) or dev_host_db.DropResult(),
    )

    code, stdout, stderr = _run(
        "dev", "clean", "--dir", str(root), "--db-name", "Bad-Name", "--confirm", "Bad-Name", "--json"
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-430"
    assert calls == []
    assert "XADM-PKG-430" in stderr


class _FakeCursor:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def execute(self, sql: str, params: object = None) -> None:
        self.connection.executed.append((sql, params))
        if self.connection.raise_on and self.connection.raise_on in sql:
            raise RuntimeError("boom")

    def fetchone(self):
        return self.connection.fetchone_value


class _FakeConnection:
    def __init__(self, fetchone_value=None, raise_on: str = "") -> None:
        self.fetchone_value = fetchone_value
        self.raise_on = raise_on
        self.executed: list[tuple[str, object]] = []
        self.closed = False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def close(self) -> None:
        self.closed = True


def test_drop_isolated_database_rejects_non_postgres_engine(monkeypatch):
    monkeypatch.setattr(dev_host_db, "_default_database_settings", lambda: {"ENGINE": "django.db.backends.sqlite3"})

    result = dev_host_db.drop_isolated_database("xadmin_dev_verify")

    assert result.dropped is False
    assert result.error is not None
    assert "PostgreSQL" in result.error


def test_drop_isolated_database_rejects_invalid_name():
    result = dev_host_db.drop_isolated_database("Bad-Name")

    assert result.dropped is False
    assert result.error is not None


def test_drop_isolated_database_connection_failure_returns_error(monkeypatch):
    def fake_connect(database):
        raise RuntimeError("refused")

    monkeypatch.setattr(dev_host_db, "_connect_maintenance", fake_connect)

    result = dev_host_db.drop_isolated_database("xadmin_dev_verify")

    assert result.dropped is False
    assert result.error is not None
    assert "连接 PostgreSQL 维护库失败" in result.error


def test_drop_isolated_database_missing_database_is_idempotent_success(monkeypatch):
    connection = _FakeConnection(fetchone_value=None)
    monkeypatch.setattr(dev_host_db, "_connect_maintenance", lambda database: connection)

    result = dev_host_db.drop_isolated_database("xadmin_dev_verify")

    assert result.dropped is False
    assert result.exists is False
    assert result.error is None
    assert connection.closed is True
    assert len(connection.executed) == 1
    assert "pg_database" in connection.executed[0][0]


def test_drop_isolated_database_terminates_connections_and_drops(monkeypatch):
    connection = _FakeConnection(fetchone_value=(1,))
    monkeypatch.setattr(dev_host_db, "_connect_maintenance", lambda database: connection)

    result = dev_host_db.drop_isolated_database("xadmin_dev_verify")

    assert result.dropped is True
    assert result.exists is True
    assert result.error is None
    assert connection.closed is True
    sqls = [sql for sql, _params in connection.executed]
    assert any("pg_terminate_backend" in sql for sql in sqls)
    terminate = next(item for item in connection.executed if "pg_terminate_backend" in item[0])
    assert terminate[1] == ("xadmin_dev_verify",)
    assert 'DROP DATABASE "xadmin_dev_verify"' in sqls


def test_drop_isolated_database_dry_run_checks_existence_only(monkeypatch):
    connection = _FakeConnection(fetchone_value=(1,))
    monkeypatch.setattr(dev_host_db, "_connect_maintenance", lambda database: connection)

    result = dev_host_db.drop_isolated_database("xadmin_dev_verify", dry_run=True)

    assert result.dropped is False
    assert result.exists is True
    assert result.error is None
    assert connection.closed is True
    assert len(connection.executed) == 1
    assert "DROP DATABASE" not in connection.executed[0][0]


def test_drop_isolated_database_drop_failure_returns_error(monkeypatch):
    connection = _FakeConnection(fetchone_value=(1,), raise_on="DROP DATABASE")
    monkeypatch.setattr(dev_host_db, "_connect_maintenance", lambda database: connection)

    result = dev_host_db.drop_isolated_database("xadmin_dev_verify")

    assert result.dropped is False
    assert result.error is not None
    assert "删除独立开发库 xadmin_dev_verify 失败" in result.error
    assert connection.closed is True


@pytest.mark.parametrize("bad", ["Xadmin_Dev", "x" * 64, "xadmin-dev"])
def test_drop_isolated_database_rejects_invalid_names(bad):
    result = dev_host_db.drop_isolated_database(bad)

    assert result.error is not None
