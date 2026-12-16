# -*- coding: utf-8 -*-
"""``xadmin`` 统一 CLI 独立入口（console script）测试。

覆盖入口自身职责：默认设置模块 / 环境覆盖、Django 初始化 fail-fast、参数透传与退出码、
``--json`` 时 stdout 只含单个合法 JSON 且诊断走 stderr。只跑只读命令，不访问数据库。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core import management

from devtools.services.xadmin_cli import entrypoint

REPO_ROOT = Path(__file__).resolve().parents[3]

VALID_MANIFEST = {
    "schemaVersion": 2,
    "id": "acme-demo",
    "name": "Acme Demo",
    "version": "0.1.0",
    "kind": "third-party",
    "backend": {"apps": ["acme_demo"]},
}


def _write_manifest(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_settings_module_defaults_to_server_settings(monkeypatch):
    monkeypatch.delenv(entrypoint.SETTINGS_ENV_VAR, raising=False)

    assert entrypoint._configure_settings_module() == "server.settings"
    assert os.environ[entrypoint.SETTINGS_ENV_VAR] == "server.settings"


def test_settings_module_env_override_is_preserved(monkeypatch):
    monkeypatch.setenv(entrypoint.SETTINGS_ENV_VAR, "custom.project.settings")

    assert entrypoint._configure_settings_module() == "custom.project.settings"
    assert os.environ[entrypoint.SETTINGS_ENV_VAR] == "custom.project.settings"


def test_main_sets_up_django_then_forwards_same_args(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(entrypoint, "_setup_django", lambda: calls.append("setup") or None)
    monkeypatch.setattr(
        management,
        "execute_from_command_line",
        lambda argv: calls.append(list(argv)),
    )

    exit_code = entrypoint.main(["package", "validate", "--json"])

    assert exit_code == 0
    assert calls == [
        "setup",
        ["xadmin", "xadmin", "package", "validate", "--json"],
    ]


def test_main_fails_fast_when_django_setup_fails(monkeypatch, capsys):
    monkeypatch.setattr(entrypoint, "_setup_django", lambda: "无法加载 Django 设置（DJANGO_SETTINGS_MODULE=x）")
    called = False

    def _unexpected(_argv):
        nonlocal called
        called = True

    monkeypatch.setattr(management, "execute_from_command_line", _unexpected)

    exit_code = entrypoint.main(["package", "list", "--json"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert called is False
    assert captured.out == ""
    assert "无法加载 Django 设置" in captured.err


def test_setup_django_returns_diagnostic_for_missing_settings_module(monkeypatch):
    monkeypatch.setenv(entrypoint.SETTINGS_ENV_VAR, "xadmin_missing_settings_module")

    def _broken_setup():
        raise ModuleNotFoundError("No module named 'xadmin_missing_settings_module'")

    monkeypatch.setattr("django.setup", _broken_setup)

    error = entrypoint._setup_django()

    assert error is not None
    assert "xadmin_missing_settings_module" in error
    assert "无法加载 Django 设置" in error


def test_main_real_process_missing_settings_fails_fast():
    env = os.environ.copy()
    env[entrypoint.SETTINGS_ENV_VAR] = "xadmin_missing_settings_module"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from devtools.services.xadmin_cli.entrypoint import main; "
                "raise SystemExit(main(['package', 'list', '--json']))"
            ),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "无法加载 Django 设置" in result.stderr


def test_validate_json_stdout_is_single_json_and_exit_zero(tmp_path, capsys):
    manifest = _write_manifest(tmp_path / "xadmin.json", VALID_MANIFEST)

    exit_code = entrypoint.main(["package", "validate", str(manifest), "--host", "5.1.0", "--json"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert json.loads(captured.out) == {"ok": True, "checked": 1, "problems": []}
    assert captured.out.strip().startswith("{") and captured.out.strip().endswith("}")


def test_validate_json_problem_uses_stderr_and_exit_one(tmp_path, capsys):
    manifest = _write_manifest(tmp_path / "xadmin.json", {**VALID_MANIFEST, "host": ">=9,<10"})

    exit_code = entrypoint.main(["package", "validate", str(manifest), "--host", "5.1.0", "--json"])
    captured = capsys.readouterr()

    assert exit_code == 1
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert [problem["code"] for problem in payload["problems"]] == ["XADM-PKG-206"]
    assert "XADM-PKG-206" in captured.err


def test_usage_error_matches_manage_py_exit_code(capsys):
    exit_code = entrypoint.main(["package"])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert "usage:" in captured.err.lower() or "required" in captured.err.lower()


def test_module_and_distro_groups_are_reachable(capsys):
    distro_code = entrypoint.main(["distro", "plan", "--preset", "core", "--json"])
    distro_out = capsys.readouterr()
    assert distro_code == 0
    distro_payload = json.loads(distro_out.out)
    assert distro_payload["ok"] is True
    assert distro_payload["lock"]["preset"] == "core"

    module_code = entrypoint.main(["module", "list", "--preset", "core", "--json"])
    module_out = capsys.readouterr()
    assert module_code == 0
    module_payload = json.loads(module_out.out)
    assert module_payload["preset"] == "core"
    assert module_payload["modules"]


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (["package", "--help"], "package"),
        (["module", "--help"], "module"),
        (["distro", "--help"], "distro"),
    ],
)
def test_group_help_is_served_by_same_command_parser(args, needle, capsys):
    assert entrypoint.main(args) == 0
    assert needle in capsys.readouterr().out
