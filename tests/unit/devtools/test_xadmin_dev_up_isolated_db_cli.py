# -*- coding: utf-8 -*-
"""``xadmin dev up --isolated-db`` 单测：库名派生/校验、连接切换、失败短路与子进程环境注入."""

from __future__ import annotations

import io
import json

import pytest
from django.conf import settings
from django.core.management import call_command

from devtools.services.xadmin_cli import dev_host, dev_host_db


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


def test_derive_db_name_is_stable_and_valid(tmp_path):
    root = tmp_path / "ws"

    name = dev_host.derive_db_name(root)

    assert name == dev_host.derive_db_name(root)
    assert name.startswith("xadmin_dev_")
    assert len(name) == len("xadmin_dev_") + 8
    assert dev_host.validate_db_name(name) is None


@pytest.mark.parametrize("bad", ["Xadmin_Dev", "a" * 64, "xadmin-dev", "xadmin dev", "xadmin.dev"])
def test_validate_db_name_rejects_invalid(bad):
    assert dev_host.validate_db_name(bad) is not None


def test_dev_up_isolated_db_dry_run_plans_database_step(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    calls = {"ensure": 0, "command": 0, "spawn": 0}

    def fake_ensure(name):
        calls["ensure"] += 1
        return None

    def fake_command(command, **options):
        calls["command"] += 1

    def fake_spawn(command, *, env, cwd):
        calls["spawn"] += 1

    monkeypatch.setattr(dev_host, "ensure_isolated_database", fake_ensure)
    monkeypatch.setattr(dev_host, "call_management_command", fake_command)
    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--isolated-db", "--dry-run", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    expected = dev_host.derive_db_name(root.resolve())
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["isolated_db"] is True
    assert payload["database"] == expected
    assert payload["db_name"] == expected
    assert payload["warnings"] == []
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
    assert "--isolated-db" in payload["next_steps"][0]
    assert expected in payload["next_steps"][0]
    assert calls == {"ensure": 0, "command": 0, "spawn": 0}
    assert stderr == ""


def test_dev_up_isolated_db_dry_run_honors_explicit_db_name(tmp_path):
    root = tmp_path / "ws"

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--isolated-db",
        "--db-name",
        "xadmin_dev_custom",
        "--dry-run",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["isolated_db"] is True
    assert payload["database"] == "xadmin_dev_custom"
    assert payload["db_name"] == "xadmin_dev_custom"


def test_dev_up_without_isolated_db_reports_empty_database(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--no-serve", "--json")

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["isolated_db"] is False
    assert payload["database"] == ""
    assert payload["db_name"] == ""
    assert payload["warnings"]
    assert any("--isolated-db" in item for item in payload["warnings"])
    assert [step["name"] for step in payload["steps"]] == ["workspace", "migrate", "load_init_json", "serve"]


@pytest.mark.parametrize("bad", ["Xadmin_Dev", "x" * 64, "xadmin-dev", "xadmin dev"])
def test_dev_up_isolated_db_invalid_db_name_short_circuits(tmp_path, monkeypatch, bad):
    root = tmp_path / "ws"
    calls = {"ensure": 0, "command": 0, "spawn": 0}
    monkeypatch.setattr(dev_host, "ensure_isolated_database", lambda name: calls.__setitem__("ensure", 1))
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: calls.__setitem__("command", 1))
    monkeypatch.setattr(dev_host, "spawn_process", lambda command, *, env, cwd: calls.__setitem__("spawn", 1))

    code, stdout, stderr = _run(
        "dev", "up", "--dir", str(root), "--isolated-db", "--db-name", bad, "--no-serve", "--json"
    )

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["isolated_db"] is True
    assert payload["database"] == ""
    assert payload["db_name"] == bad
    assert payload["problems"][0]["code"] == "XADM-PKG-430"
    assert payload["steps"][0]["status"] == "skipped"
    assert calls == {"ensure": 0, "command": 0, "spawn": 0}
    assert not root.exists()
    assert "XADM-PKG-430" in stderr


def test_dev_up_invalid_db_name_without_isolated_db_is_rejected(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    commands: list[str] = []
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: commands.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--db-name", "Bad-Name", "--no-serve", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["isolated_db"] is False
    assert payload["database"] == ""
    assert payload["problems"][0]["code"] == "XADM-PKG-430"
    assert commands == []
    assert not root.exists()
    assert "XADM-PKG-430" in stderr


def test_dev_up_valid_db_name_without_isolated_db_is_ignored(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)

    code, stdout, stderr = _run(
        "dev", "up", "--dir", str(root), "--db-name", "xadmin_dev_custom", "--dry-run", "--json"
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["isolated_db"] is False
    assert payload["database"] == ""
    assert payload["db_name"] == ""


def test_dev_up_isolated_db_switches_connection_before_migrate_and_restores(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    db_name = "xadmin_dev_verify"
    original = settings.DATABASES["default"]["NAME"]
    ensured: list[str] = []
    seen: list[tuple[str, object]] = []

    def fake_ensure(name):
        ensured.append(name)
        return None

    def fake_command(command, **options):
        seen.append((command, settings.DATABASES["default"]["NAME"]))

    monkeypatch.setattr(dev_host, "ensure_isolated_database", fake_ensure)
    monkeypatch.setattr(dev_host, "call_management_command", fake_command)

    code, stdout, stderr = _run(
        "dev",
        "up",
        "--dir",
        str(root),
        "--isolated-db",
        "--db-name",
        db_name,
        "--with-demo",
        "--no-serve",
        "--json",
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert ensured == [db_name]
    assert seen == [("migrate", db_name), ("load_init_json", db_name), ("seed_demo_all", db_name)]
    assert settings.DATABASES["default"]["NAME"] == original
    assert payload["ok"] is True
    assert payload["prepared"] is True
    assert payload["isolated_db"] is True
    assert payload["database"] == db_name
    assert payload["db_name"] == db_name
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "database": "ok",
        "migrate": "ok",
        "load_init_json": "ok",
        "seed_demo_all": "ok",
        "serve": "skipped",
    }
    assert "--isolated-db" in payload["next_command"]
    assert db_name in payload["next_command"]
    assert stderr == ""


def test_dev_up_isolated_db_create_failure_short_circuits(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    ensured: list[str] = []
    commands: list[str] = []

    def fake_ensure(name):
        ensured.append(name)
        return "连接 PostgreSQL 维护库失败：boom"

    monkeypatch.setattr(dev_host, "ensure_isolated_database", fake_ensure)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: commands.append(command))

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--isolated-db", "--no-serve", "--json")

    assert code == 1
    payload = json.loads(stdout)
    assert payload["ok"] is False
    assert payload["problems"][0]["code"] == "XADM-PKG-431"
    assert "boom" in payload["problems"][0]["message"]
    assert ensured == [dev_host.derive_db_name(root.resolve())]
    assert commands == []
    statuses = {step["name"]: step["status"] for step in payload["steps"]}
    assert statuses == {
        "workspace": "created",
        "database": "error",
        "migrate": "skipped",
        "load_init_json": "skipped",
        "serve": "skipped",
    }
    assert "XADM-PKG-431" in stderr


def test_dev_up_isolated_db_serve_injects_db_database_env(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = tmp_path / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    db_name = "xadmin_dev_verify"
    spawned: dict = {}
    process = _FakeProcess()

    def fake_wait(proc):
        raise KeyboardInterrupt

    def fake_spawn(command, *, env, cwd):
        spawned.update({"command": command, "env": env, "cwd": cwd})
        return process

    monkeypatch.delenv("DB_DATABASE", raising=False)
    monkeypatch.setattr(dev_host, "ensure_isolated_database", lambda name: None)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)
    monkeypatch.setattr(dev_host, "wait_process", fake_wait)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--isolated-db", "--db-name", db_name, "--json")

    assert code == 0, stderr
    env = spawned["env"]
    assert env["DB_DATABASE"] == db_name
    assert json.loads(env["XADMIN_CONFIG_OVERRIDES"])["DB_DATABASE"] == db_name
    assert env["XADMIN_PLUGIN_RUNTIME_DIR"] == str(root.resolve() / "plugins_runtime")
    assert env["XADMIN_PROCESS_ROLE"] == "web"
    assert process.terminated is True
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert payload["serving"] is True
    assert payload["database"] == db_name
    assert db_name in payload["next_steps"][0]


def test_dev_up_serve_without_isolated_db_does_not_inject_db_database_env(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    manage_py = tmp_path / "manage.py"
    manage_py.write_text("# stub\n", encoding="utf-8")
    spawned: dict = {}
    process = _FakeProcess(exit_code=0)

    def fake_spawn(command, *, env, cwd):
        spawned.update({"command": command, "env": env, "cwd": cwd})
        return process

    monkeypatch.delenv("DB_DATABASE", raising=False)
    monkeypatch.setattr(dev_host, "call_management_command", lambda command, **options: None)
    monkeypatch.setattr(dev_host, "locate_manage_py", lambda cwd=None: manage_py)
    monkeypatch.setattr(dev_host, "spawn_process", fake_spawn)
    monkeypatch.setattr(dev_host, "wait_process", lambda proc: 0)

    code, stdout, stderr = _run("dev", "up", "--dir", str(root), "--json")

    assert code == 0, stderr
    assert "DB_DATABASE" not in spawned["env"]
    assert spawned["env"]["XADMIN_PROCESS_ROLE"] == "web"
    payload = json.loads(stdout)
    assert payload["isolated_db"] is False
    assert payload["database"] == ""


def test_ensure_isolated_database_rejects_non_postgres_engine(monkeypatch):
    monkeypatch.setattr(dev_host_db, "_default_database_settings", lambda: {"ENGINE": "django.db.backends.sqlite3"})

    message = dev_host_db.ensure_isolated_database("xadmin_dev_verify")

    assert message is not None
    assert "PostgreSQL" in message


def test_ensure_isolated_database_rejects_invalid_name():
    message = dev_host_db.ensure_isolated_database("Bad-Name")

    assert message is not None


def test_isolated_database_context_restores_name_on_error():
    original = settings.DATABASES["default"]["NAME"]

    with pytest.raises(RuntimeError):
        with dev_host.isolated_database("xadmin_dev_verify"):
            assert settings.DATABASES["default"]["NAME"] == "xadmin_dev_verify"
            raise RuntimeError("boom")

    assert settings.DATABASES["default"]["NAME"] == original
