#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev up``：一键开发宿主（工作区 → 迁移 + 内置种子 → 可选演示数据 → 启动最小宿主）.

流程：

1. 准备工作区：目录缺失或生成文件不全时补齐最小工作区（已有 ``config.yml`` 不覆盖）；
2. ``--isolated-db`` 时确保独立开发库存在（缺省按工作区路径派生 ``xadmin_dev_<8 位 sha1>``，
   ``--db-name`` 指定库名），内存内把默认连接切到独立库后执行数据库步骤（退出即恢复）；
3. 准备数据库：经 Django ``call_command`` 依次执行 ``migrate --noinput``、``load_init_json``，
   ``--with-demo`` 时追加 ``seed_demo_all``（演示账号 ``admin/admin123``）；
4. ``--dry-run`` 只生成工作区与执行计划，不写库、不启动子进程；``--no-serve`` 只做准备；
5. 默认以子进程启动 ``manage.py runserver <host>:<port> --noreload``，注入
   ``XADMIN_PLUGIN_RUNTIME_DIR`` / ``XADMIN_PROCESS_ROLE=web``（独立库模式追加 ``DB_DATABASE`` 与
   ``XADMIN_CONFIG_OVERRIDES={"DB_DATABASE": ...}``，后者优先级高于 config.yml），
   前台等待；``KeyboardInterrupt`` 时终止子进程并优雅退出（退出码 0）；
6. ``--container`` 时改由独立 Docker 容器承载 runserver（数据库步骤仍在宿主执行），
   实现见 ``dev_container.py``。

``--json`` 时 stdout 输出合法 JSON（``--dry-run`` / ``--no-serve`` 为单个文档；启动分支先输出
启动载荷再阻塞等待），问题与诊断写 stderr；失败退出码 1。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services.plugin_runtime_store import problem_dict
from devtools.services.xadmin_cli import dev_container
from devtools.services.xadmin_cli.dev_host_db import (
    DB_NAME_ENV,
    derive_db_name,
    ensure_isolated_database,
    isolated_database,
    validate_db_name,
)

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DEMO_ACCOUNT",
    "call_management_command",
    "derive_db_name",
    "ensure_isolated_database",
    "ensure_workspace",
    "isolated_database",
    "locate_manage_py",
    "run_dev_up",
    "spawn_process",
    "terminate_process",
    "validate_db_name",
    "wait_process",
]

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8896
DEMO_ACCOUNT = "admin/admin123"
RUNTIME_DIR_ENV = "XADMIN_PLUGIN_RUNTIME_DIR"
PROCESS_ROLE_ENV = "XADMIN_PROCESS_ROLE"
CONFIG_OVERRIDES_ENV = "XADMIN_CONFIG_OVERRIDES"
SERVE_ROLE = "web"


def _merge_config_overrides(existing: str | None, updates: dict[str, Any]) -> str:
    """合并已有配置覆盖 JSON 与本次注入项（已有值非对象 / 非法时丢弃）。"""
    merged: dict[str, Any] = {}
    if existing:
        try:
            parsed = json.loads(existing)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            merged.update(parsed)
    merged.update(updates)
    return json.dumps(merged, ensure_ascii=False)


def call_management_command(command: str, **options: Any) -> None:
    """执行 Django 管理命令（独立函数便于单测替换）。"""

    from django.core.management import call_command

    call_command(command, **options)


def spawn_process(command: list[str], *, env: dict[str, str], cwd: str) -> subprocess.Popen[bytes]:
    """启动宿主子进程（独立函数便于单测替换）。"""

    return subprocess.Popen(command, env=env, cwd=cwd)


def wait_process(process: Any) -> int:
    """等待宿主子进程退出并返回退出码（独立函数便于单测替换）。"""

    return int(process.wait() or 0)


def terminate_process(process: Any) -> None:
    """终止宿主子进程：先 ``terminate``，超时再 ``kill``。"""

    try:
        process.terminate()
    except OSError:
        return
    try:
        process.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        try:
            process.kill()
        except OSError:
            return


def _settings_base_dir() -> Path | None:
    try:
        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured

        base = str(getattr(settings, "BASE_DIR", "") or "").strip()
    except (ImportError, ImproperlyConfigured):
        return None
    return Path(base) if base else None


def locate_manage_py(cwd: Path | None = None) -> Path | None:
    """定位宿主 ``manage.py``：当前工作目录优先，其次 ``settings.BASE_DIR`` 及其父目录。"""

    current = Path(cwd) if cwd is not None else Path.cwd()
    candidate = current / "manage.py"
    if candidate.is_file():
        return candidate
    base = _settings_base_dir()
    if base is None:
        return None
    for parent in (base, base.parent):
        candidate = parent / "manage.py"
        if candidate.is_file():
            return candidate
    return None


def ensure_workspace(root: Path, preset: str) -> tuple[list[str], list[Problem]]:
    """补齐最小工作区文件（仅写缺失项，已有文件不覆盖）；返回新建文件与问题列表。"""

    from devtools.services.xadmin_cli.dev_workspace import _workspace_files, _write_workspace

    if root.exists() and not root.is_dir():
        return [], [Problem(code="XADM-PKG-409", message=f"目标路径不是目录：{root}", path=str(root))]
    files = _workspace_files(root, preset)
    missing = {relative: content for relative, content in files.items() if not (root / relative).exists()}
    if not missing:
        return [], []
    try:
        _write_workspace(root, missing)
    except OSError as exc:
        return [], [Problem(code="XADM-PKG-409", message=f"写入工作区失败：{exc}", path=str(root))]
    return list(missing), []


def _resolve_root(options: dict[str, Any]) -> Path:
    from devtools.services.xadmin_cli.dev_workspace import DEFAULT_WORKSPACE_DIRNAME

    raw_dir = str(options.get("dir") or "").strip()
    return (Path(raw_dir).expanduser() if raw_dir else Path.cwd() / DEFAULT_WORKSPACE_DIRNAME).resolve()


def _build_steps(with_demo: bool, isolated_db: bool = False) -> list[dict[str, Any]]:
    names = ["workspace"]
    if isolated_db:
        names.append("database")
    names.extend(["migrate", "load_init_json"])
    if with_demo:
        names.append("seed_demo_all")
    names.append("serve")
    return [{"name": name, "status": "planned"} for name in names]


def _set_status(steps: list[dict[str, Any]], name: str, status: str) -> None:
    for step in steps:
        if step.get("name") == name:
            step["status"] = status
            return


def _database_steps(with_demo: bool) -> list[tuple[str, str, dict[str, Any]]]:
    items: list[tuple[str, str, dict[str, Any]]] = [
        ("migrate", "migrate", {"interactive": False}),
        ("load_init_json", "load_init_json", {}),
    ]
    if with_demo:
        items.append(("seed_demo_all", "seed_demo_all", {}))
    return items


def _run_database_steps(steps: list[dict[str, Any]], with_demo: bool, db_name: str = "") -> list[Problem]:
    problems: list[Problem] = []
    context = isolated_database(db_name) if db_name else nullcontext()
    with context:
        for step_name, command, kwargs in _database_steps(with_demo):
            if problems:
                _set_status(steps, step_name, "skipped")
                continue
            try:
                call_management_command(command, **kwargs)
            except Exception as exc:  # noqa: BLE001 管理命令失败转结构化问题
                _set_status(steps, step_name, "error")
                problems.append(Problem(code="XADM-PKG-409", message=f"执行 {command} 失败：{exc}"))
                continue
            _set_status(steps, step_name, "ok")
    if problems:
        _set_status(steps, "serve", "skipped")
    return problems


def _serve_command_text(
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    db_name: str = "",
    container: dict[str, str] | None = None,
) -> str:
    parts = ["python", "manage.py", "xadmin", "dev", "up", "--dir", str(root), "--host", host, "--port", str(port)]
    if with_demo:
        parts.append("--with-demo")
    if db_name:
        parts.extend(["--isolated-db", "--db-name", db_name])
    parts.extend(dev_container.container_cli_flags(container))
    return shlex.join(parts)


def _up_next_steps(
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    *,
    serve: bool,
    db_name: str = "",
    container: dict[str, str] | None = None,
) -> list[str]:
    plugin_root = root / "plugins"
    command = _serve_command_text(root, host, port, with_demo, db_name, container)
    first = f"初始化并启动最小宿主：{command}" if serve else f"仅初始化（不启动宿主）：{command} --no-serve"
    return [
        first,
        f"本地调试插件：python manage.py xadmin dev {plugin_root / '<插件目录>'} --once",
        f"安装插件写库 / 菜单：python manage.py xadmin package install {plugin_root / '<插件目录>'}",
    ]


def _prepared_payload(
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    db_name: str = "",
    container: dict[str, str] | None = None,
) -> dict[str, Any]:
    command = _serve_command_text(root, host, port, with_demo, db_name, container)
    plugin_root = root / "plugins"
    data: dict[str, Any] = {
        "ok": True,
        "prepared": True,
        "next_command": command,
        "next_steps": [
            f"启动最小宿主：{command}",
            f"本地调试插件：python manage.py xadmin dev {plugin_root / '<插件目录>'} --once",
        ],
    }
    if with_demo:
        data["demo_account"] = DEMO_ACCOUNT
    return data


def _human_up_lines(payload: dict[str, Any]) -> list[str]:
    lines = [
        f"[xadmin dev up] 工作区：{payload.get('root')}（预设 {payload.get('preset')}）",
        "  步骤：",
    ]
    for step in payload.get("steps") or []:
        lines.append(f"    - {step.get('name')}：{step.get('status')}")
    if payload.get("isolated_db"):
        lines.append(f"  独立开发库：{payload.get('database')}")
    container = payload.get("container")
    if isinstance(container, dict) and container.get("enabled"):
        lines.append(f"  容器：{container.get('name')}（镜像 {container.get('image')}）")
        if container.get("network"):
            lines.append(f"  容器网络：{container.get('network')}")
    if payload.get("dry_run"):
        lines.append("  模式：dry-run（未执行数据库操作，未启动子进程）")
    if payload.get("prepared"):
        lines.append("  初始化完成（--no-serve，未启动宿主）")
    if payload.get("url"):
        lines.append(f"  宿主地址：{payload.get('url')}")
    if payload.get("command"):
        lines.append(f"  启动命令：{shlex.join(payload.get('command') or [])}")
    if payload.get("demo_account"):
        lines.append(f"  演示账号：{payload.get('demo_account')}")
    if payload.get("next_command"):
        lines.append(f"  下一步启动：{payload.get('next_command')}")
    if payload.get("serving"):
        lines.append("  按 Ctrl+C 停止宿主")
    next_steps = payload.get("next_steps") or []
    if next_steps:
        lines.append("下一步：")
        lines.extend(f"  {index}. {step}" for index, step in enumerate(next_steps, start=1))
    return lines


def _write_problem_line(stderr: Any, problem: Problem) -> None:
    stderr.write(f"[{problem.code}] {problem.message}\n")


def _emit_up(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool) -> None:
    if json_output:
        stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for line in _human_up_lines(payload):
            stdout.write(line + "\n")
    for item in payload.get("problems") or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "")
            message = str(item.get("message") or "")
            stderr.write(f"[{code}] {message}\n" if code else f"{message}\n")


def _serve_host(
    payload: dict[str, Any],
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    steps: list[dict[str, Any]],
    stdout: Any,
    stderr: Any,
    json_output: bool,
) -> int:
    manage_py = locate_manage_py()
    if manage_py is None:
        _set_status(steps, "serve", "error")
        problem = Problem(
            code="XADM-PKG-409",
            message=(
                "未找到宿主 manage.py（请在 xadmin-server 目录执行，"
                f"或手动运行：python manage.py runserver {host}:{port} --noreload）"
            ),
        )
        payload.update({"ok": False, "problems": [problem_dict(problem)]})
        _emit_up(stdout, stderr, payload, json_output)
        return 1
    command = [sys.executable, str(manage_py), "runserver", f"{host}:{port}", "--noreload"]
    env = dict(os.environ)
    env[RUNTIME_DIR_ENV] = str(root / "plugins_runtime")
    env[PROCESS_ROLE_ENV] = SERVE_ROLE
    db_name = str(payload.get("database") or "")
    if db_name:
        env[DB_NAME_ENV] = db_name
        env[CONFIG_OVERRIDES_ENV] = _merge_config_overrides(env.get(CONFIG_OVERRIDES_ENV), {"DB_DATABASE": db_name})
    try:
        process = spawn_process(command, env=env, cwd=str(manage_py.parent))
    except OSError as exc:
        _set_status(steps, "serve", "error")
        problem = Problem(code="XADM-PKG-409", message=f"启动宿主进程失败：{exc}")
        payload.update({"ok": False, "problems": [problem_dict(problem)]})
        _emit_up(stdout, stderr, payload, json_output)
        return 1
    _set_status(steps, "serve", "running")
    payload.update(
        {
            "ok": True,
            "serving": True,
            "command": command,
            "url": f"http://127.0.0.1:{port}/",
            "next_steps": _up_next_steps(root, host, port, with_demo, serve=True, db_name=db_name),
        }
    )
    if with_demo:
        payload["demo_account"] = DEMO_ACCOUNT
    _emit_up(stdout, stderr, payload, json_output)
    try:
        exit_code = wait_process(process)
    except KeyboardInterrupt:
        terminate_process(process)
        if not json_output:
            stdout.write("[xadmin dev up] 已停止宿主\n")
        return 0
    if exit_code != 0:
        _write_problem_line(
            stderr,
            Problem(code="XADM-PKG-409", message=f"宿主进程退出码 {exit_code}：{shlex.join(command)}"),
        )
        return 1
    return 0


def run_dev_up(options: dict[str, Any], stdout: Any, stderr: Any) -> int:
    """``xadmin dev up``：准备工作区与数据库，并可选启动最小宿主。"""

    json_output = bool(options.get("json_output"))
    preset = str(options.get("preset") or "core")
    root = _resolve_root(options)
    host = str(options.get("host") or DEFAULT_HOST)
    port = int(options.get("port") or DEFAULT_PORT)
    with_demo = bool(options.get("with_demo"))
    no_serve = bool(options.get("no_serve"))
    dry_run = bool(options.get("dry_run"))
    isolated_db = bool(options.get("isolated_db"))
    container = dev_container.container_settings(options, root)
    requested_db = str(options.get("db_name") or "").strip()
    derived_db = derive_db_name(root) if isolated_db else ""
    candidate_db = (requested_db or derived_db) if isolated_db else ""
    db_error = validate_db_name(requested_db or derived_db) if (isolated_db or requested_db) else None
    steps = _build_steps(with_demo, isolated_db=isolated_db)
    if db_error is not None:
        problems: list[Problem] = [Problem(code="XADM-PKG-409", message=db_error)]
        _set_status(steps, "workspace", "skipped")
    else:
        created, problems = ensure_workspace(root, preset)
        _set_status(steps, "workspace", "error" if problems else ("created" if created else "existing"))
    db_name = candidate_db if db_error is None else ""
    payload: dict[str, Any] = {
        "ok": not problems,
        "dry_run": dry_run,
        "root": str(root),
        "preset": preset,
        "host": host,
        "port": port,
        "with_demo": with_demo,
        "isolated_db": isolated_db,
        "database": db_name,
        "db_name": db_name or (requested_db if isolated_db else ""),
        "steps": steps,
        "problems": [problem_dict(item) for item in problems],
        "next_steps": [],
    }
    if problems:
        _emit_up(stdout, stderr, payload, json_output)
        return 1
    if dry_run:
        if no_serve:
            _set_status(steps, "serve", "skipped")
        dev_container.attach_plan(payload, root, port, db_name, container)
        payload["next_steps"] = _up_next_steps(
            root, host, port, with_demo, serve=not no_serve, db_name=db_name, container=container
        )
        _emit_up(stdout, stderr, payload, json_output)
        return 0
    if db_name:
        error = ensure_isolated_database(db_name)
        if error:
            _set_status(steps, "database", "error")
            for step in steps:
                if step.get("name") not in ("workspace", "database"):
                    step["status"] = "skipped"
            payload["ok"] = False
            payload["problems"] = [problem_dict(Problem(code="XADM-PKG-409", message=error))]
            _emit_up(stdout, stderr, payload, json_output)
            return 1
        _set_status(steps, "database", "ok")
    problems = _run_database_steps(steps, with_demo, db_name)
    if problems:
        payload["ok"] = False
        payload["problems"] = [problem_dict(item) for item in problems]
        _emit_up(stdout, stderr, payload, json_output)
        return 1
    if no_serve:
        _set_status(steps, "serve", "skipped")
        payload.update(_prepared_payload(root, host, port, with_demo, db_name, container))
        dev_container.attach_plan(payload, root, port, db_name, container)
        _emit_up(stdout, stderr, payload, json_output)
        return 0
    if container:
        return dev_container.serve_container(
            payload, root, host, port, with_demo, steps, stdout, stderr, json_output, container
        )
    return _serve_host(payload, root, host, port, with_demo, steps, stdout, stderr, json_output)
