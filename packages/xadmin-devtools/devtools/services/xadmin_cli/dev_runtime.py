#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev up`` 无宿主最小运行时：固定镜像容器承载后端与数据库步骤.

仅在无宿主 ``manage.py`` 且未显式指定宿主 ``DJANGO_SETTINGS_MODULE`` 时启用；
``docker run -d ... sleep`` 启动/复用常驻容器，数据库步骤经 ``docker exec`` 在容器内执行，
最后经 ``docker exec ... runserver`` 前台托管；Docker 不可用返回结构化问题与修复指引。
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services.plugin_runtime_store import problem_dict
from devtools.services.xadmin_cli import dev_container
from devtools.services.xadmin_cli.dev_container import emit_up, write_problem_line
from devtools.services.xadmin_cli.dev_host_db import DB_INIT_SCRIPT, DB_NAME_ENV

DEFAULT_RUNTIME_IMAGE_REPO = "nineaiyu/xadmin-server"
RUNTIME_IMAGE_ENV = "XADMIN_RUNTIME_IMAGE"
MINIMAL_SETTINGS_MODULE = "xadmin_cli.minimal_settings"
RUNTIME_WORKSPACE_MOUNT = "/data/xadmin-workspace"
RUNTIME_CONFIG_TARGET = "/data/xadmin-server/config.yml"
RUNTIME_RUNTIME_DIR = f"{RUNTIME_WORKSPACE_MOUNT}/plugins_runtime"
RUNTIME_KEEPALIVE = "sleep"
# 宿主环境变量透传到容器（config.yml 未定义时由容器内 config 读取；值不落 argv）
RUNTIME_PASS_ENV_KEYS = (
    "DB_ENGINE",
    "DB_HOST",
    "DB_PORT",
    "DB_USER",
    "DB_PASSWORD",
    "DB_DATABASE",
    "REDIS_HOST",
    "REDIS_PORT",
    "REDIS_PASSWORD",
)


def resolve_runtime_image(options: dict[str, Any] | None = None, env: Mapping[str, str] | None = None) -> str:
    """解析最小运行时镜像：显式参数 > 环境变量 > 默认镜像仓 + 宿主版本标签。"""

    explicit = str((options or {}).get("runtime_image") or "").strip()
    if explicit:
        return explicit
    environ = env if env is not None else os.environ
    env_image = str(environ.get(RUNTIME_IMAGE_ENV) or "").strip()
    if env_image:
        return env_image
    from devtools.services.xadmin_cli import dev_host

    return f"{DEFAULT_RUNTIME_IMAGE_REPO}:{dev_host._host_version()}"


def apply_host_repo_error(
    problems: list[Problem],
    host_repo_error: str,
    steps: list[dict[str, Any]],
) -> list[Problem]:
    """显式 ``--host-repo`` 未找到 manage.py 时补齐问题并把后续步骤标记为 skipped。"""

    if problems or not host_repo_error:
        return problems
    for step in steps:
        if step.get("name") != "workspace":
            step["status"] = "skipped"
    return [Problem(code="XADM-PKG-409", message=host_repo_error)]


def should_use_minimal_runtime(manage_py: Path | None, env: Mapping[str, str] | None = None) -> bool:
    """是否需要最小运行时：无宿主 manage.py 且未显式指向宿主/自定义设置模块。"""

    if manage_py is not None:
        return False
    environ = env if env is not None else os.environ
    explicit = str(environ.get("DJANGO_SETTINGS_MODULE") or "").strip()
    return not explicit or explicit == MINIMAL_SETTINGS_MODULE


def resolve_host_manage_py(options: dict[str, Any]) -> tuple[Path | None, str]:
    """解析宿主 manage.py：``--host-repo`` 显式路径优先，否则沿用自动探测。"""

    from devtools.services.xadmin_cli import dev_host

    raw = str(options.get("host_repo") or "").strip()
    if not raw:
        return dev_host.locate_manage_py(), ""
    candidate = Path(raw).expanduser()
    if candidate.is_file():
        return candidate, ""
    manage_py = candidate / "manage.py"
    if manage_py.is_file():
        return manage_py, ""
    return None, f"指定的宿主仓库未找到 manage.py：{candidate}"


def docker_available() -> bool:
    """Docker CLI 是否可用（守护进程不可用会在启动容器时转为结构化问题）。"""

    return shutil.which("docker") is not None


def resolve_runtime_network(options: dict[str, Any]) -> str:
    """解析容器网络：显式 ``--container-network`` 原样使用，否则自动探测默认开发栈网络。"""

    requested = str(options.get("container_network") or "").strip()
    if requested:
        return requested
    return dev_container.resolve_container_network("")


def _runtime_env_map(db_name: str, existing: str | None) -> dict[str, str]:
    from devtools.services.xadmin_cli import dev_host

    env_map: dict[str, str] = {
        dev_host.RUNTIME_DIR_ENV: RUNTIME_RUNTIME_DIR,
        dev_host.PROCESS_ROLE_ENV: dev_host.SERVE_ROLE,
        "DEBUG": "true",
    }
    if db_name:
        env_map[DB_NAME_ENV] = db_name
    merged = dev_host._merge_config_overrides(existing, {DB_NAME_ENV: db_name} if db_name else {})
    if merged != "{}":
        env_map[dev_host.CONFIG_OVERRIDES_ENV] = merged
    return env_map


def _exec_argv(name: str, *args: str) -> list[str]:
    return ["docker", "exec", name, "python", *args]


def _manage_argv(name: str, *args: str) -> list[str]:
    return _exec_argv(name, "manage.py", *args)


def build_runtime_plan(
    *,
    root: Path,
    port: int,
    image: str,
    name: str,
    network: str = "",
    db_name: str = "",
    host_overrides: str | None = None,
    publish_port: bool = True,
) -> dict[str, Any]:
    """生成最小运行时计划（容器启动 argv、挂载、环境变量与各步骤 exec 命令）。"""

    from devtools.services.xadmin_cli import dev_host

    existing = host_overrides if host_overrides is not None else os.environ.get(dev_host.CONFIG_OVERRIDES_ENV)
    env_map = _runtime_env_map(db_name, existing)
    pass_env = [key for key in RUNTIME_PASS_ENV_KEYS if key not in env_map and os.environ.get(key) not in (None, "")]
    mounts = [f"{root}:{RUNTIME_WORKSPACE_MOUNT}"]
    config_file = root / "config.yml"
    if config_file.is_file():
        mounts.append(f"{config_file}:{RUNTIME_CONFIG_TARGET}:ro")
    argv: list[str] = ["docker", "run", "-d", "--name", name, "--add-host=host.docker.internal:host-gateway"]
    if network:
        argv.extend(["--network", network])
    if publish_port:
        argv.extend(["-p", f"{port}:{port}"])
    for mount in mounts:
        argv.extend(["-v", mount])
    for key, value in env_map.items():
        argv.extend(["-e", f"{key}={value}"])
    for key in pass_env:
        argv.extend(["-e", key])
    argv.extend([image, RUNTIME_KEEPALIVE])
    commands: dict[str, list[str]] = {
        "migrate": _manage_argv(name, "migrate", "--noinput"),
        "load_init_json": _manage_argv(name, "load_init_json"),
        "seed_demo_all": _manage_argv(name, "seed_demo_all"),
        "serve": _manage_argv(name, "runserver", f"0.0.0.0:{port}", "--noreload"),
    }
    if db_name:
        commands["database"] = _exec_argv(name, "-c", DB_INIT_SCRIPT, db_name)
    return {
        "enabled": True,
        "mode": "minimal-runtime",
        "image": image,
        "name": name,
        "network": network,
        "argv": argv,
        "mounts": mounts,
        "env": env_map,
        "pass_env": pass_env,
        "commands": commands,
    }


def runtime_serve_command(
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    db_name: str,
    image: str,
) -> str:
    """构造最小运行时下一步启动命令文本。"""

    parts = ["xadmin", "dev", "up", "--dir", str(root), "--host", host, "--port", str(port)]
    if with_demo:
        parts.append("--with-demo")
    if db_name:
        parts.extend(["--isolated-db", "--db-name", db_name])
    if image:
        parts.extend(["--runtime-image", image])
    return shlex.join(parts)


def runtime_next_steps(
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    db_name: str,
    image: str,
    *,
    serve: bool,
) -> list[str]:
    """最小运行时下一步提示（无宿主 manage.py，统一用 ``xadmin`` 命令）。"""

    plugin_root = root / "plugins"
    command = runtime_serve_command(root, host, port, with_demo, db_name, image)
    first = f"启动最小运行时：{command}" if serve else f"仅初始化（不启动最小运行时）：{command} --no-serve"
    return [
        first,
        f"本地调试插件：xadmin dev {plugin_root / '<插件目录>'} --once",
        f"安装插件写库 / 菜单：xadmin dev up --dir {root}",
    ]


def run_command(argv: list[str], *, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """执行同步命令（独立函数便于单测替换）。"""

    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=timeout)


def _safe_run(argv: list[str], *, timeout: float | None = None) -> tuple[Any | None, str]:
    try:
        return run_command(argv, timeout=timeout), ""
    except FileNotFoundError as exc:
        return None, f"未找到 docker CLI：{exc}"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)


def _result_error(result: Any) -> str:
    code = getattr(result, "returncode", 1)
    stderr = str(getattr(result, "stderr", "") or "").strip()
    stdout = str(getattr(result, "stdout", "") or "").strip()
    detail = stderr or stdout
    if detail:
        return f"退出码 {code}：{detail[-500:]}"
    return f"退出码 {code}"


def _container_exit_detail(name: str) -> str:
    info, _ = _safe_run(["docker", "inspect", "-f", "{{.State.Status}} (exit {{.State.ExitCode}})", name], timeout=30)
    logs, _ = _safe_run(["docker", "logs", "--tail", "20", name], timeout=30)
    parts = [
        str(getattr(info, "stdout", "") or "").strip(),
        str(getattr(logs, "stdout", "") or "").strip(),
        str(getattr(logs, "stderr", "") or "").strip(),
    ]
    return "；".join(item for item in parts if item)[-500:]


def _container_running(name: str) -> tuple[bool, str]:
    state, error = _safe_run(["docker", "inspect", "-f", "{{.State.Running}}", name], timeout=30)
    if (
        state is not None
        and state.returncode == 0
        and str(getattr(state, "stdout", "") or "").strip().lower() == "true"
    ):
        return True, ""
    detail = _container_exit_detail(name)
    return False, f"容器启动后未保持运行：{detail or error or '未知原因'}"


def start_runtime_container(plan: dict[str, Any]) -> tuple[bool, str]:
    """启动或复用常驻容器：已运行直接复用，已停止 ``docker start``，不存在则 ``docker run -d``。"""

    name = str(plan.get("name") or "")
    inspect, error = _safe_run(["docker", "inspect", "-f", "{{.State.Running}}", name], timeout=30)
    if inspect is not None and inspect.returncode == 0:
        if str(getattr(inspect, "stdout", "") or "").strip().lower() == "true":
            return True, ""
        started, start_error = _safe_run(["docker", "start", name], timeout=60)
        if started is not None and started.returncode == 0:
            return _container_running(name)
        return False, start_error or _result_error(started)
    if inspect is not None and error:
        return False, error
    created, create_error = _safe_run(list(plan.get("argv") or []), timeout=600)
    if created is not None and created.returncode == 0:
        return _container_running(name)
    return False, create_error or _result_error(created)


def cleanup_runtime_container(plan: dict[str, Any]) -> None:
    """清理常驻容器（强制删除，失败忽略）。"""

    name = str(plan.get("name") or "")
    if not name:
        return
    _safe_run(["docker", "rm", "-f", name], timeout=30)


def _mark_failure(steps: list[dict[str, Any]], failed: str) -> None:
    seen = False
    for step in steps:
        if step.get("name") == failed:
            step["status"] = "error"
            seen = True
            continue
        if seen:
            step["status"] = "skipped"


def _first_pending_step(steps: list[dict[str, Any]]) -> str:
    for step in steps:
        if step.get("name") == "workspace":
            continue
        if step.get("status") == "planned":
            return str(step.get("name") or "serve")
    return "serve"


def _docker_unavailable_message(image: str) -> str:
    return (
        f"未找到宿主 manage.py，且未检测到 Docker CLI，无法启动最小运行时（镜像 {image}）。"
        "请安装并启动 Docker / OrbStack 后重试；或显式指定宿主仓库 --host-repo <xadmin-server 路径>，"
        "或设置 DJANGO_SETTINGS_MODULE 后重试"
    )


def _runtime_hint(image: str, network: str) -> str:
    return (
        f"请检查 Docker / OrbStack 是否已启动、镜像 {image} 是否可拉取（docker pull {image}）与网络 {network or '默认'}"
    )


def _fail(
    payload: dict[str, Any],
    problem: Problem,
    stdout: Any,
    stderr: Any,
    json_output: bool,
) -> int:
    payload.update({"ok": False, "problems": [problem_dict(problem)]})
    emit_up(stdout, stderr, payload, json_output)
    return 1


def _run_container_steps(
    plan: dict[str, Any],
    steps: list[dict[str, Any]],
    db_name: str,
    with_demo: bool,
) -> Problem | None:
    from devtools.services.xadmin_cli import dev_host

    commands = plan["commands"]
    items: list[tuple[str, list[str]]] = []
    if db_name:
        items.append(("database", commands["database"]))
    items.extend([("migrate", commands["migrate"]), ("load_init_json", commands["load_init_json"])])
    if with_demo:
        items.append(("seed_demo_all", commands["seed_demo_all"]))
    for step_name, argv in items:
        result, error = _safe_run(argv)
        if result is None or result.returncode != 0:
            _mark_failure(steps, step_name)
            detail = error or _result_error(result)
            return Problem(code="XADM-PKG-409", message=f"最小运行时执行 {step_name} 失败：{detail}")
        dev_host._set_status(steps, step_name, "ok")
    return None


def _serve_runtime(
    payload: dict[str, Any],
    plan: dict[str, Any],
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    db_name: str,
    steps: list[dict[str, Any]],
    stdout: Any,
    stderr: Any,
    json_output: bool,
    image: str,
) -> int:
    from devtools.services.xadmin_cli import dev_host

    command = list(plan["commands"]["serve"])
    try:
        process = dev_host.spawn_process(command, env=dict(os.environ), cwd=str(root))
    except OSError as exc:
        _mark_failure(steps, "serve")
        cleanup_runtime_container(plan)
        return _fail(
            payload, Problem(code="XADM-PKG-409", message=f"启动最小运行时进程失败：{exc}"), stdout, stderr, json_output
        )
    dev_host._set_status(steps, "serve", "running")
    payload.update(
        {
            "ok": True,
            "serving": True,
            "command": command,
            "url": f"http://127.0.0.1:{port}/",
            "next_steps": runtime_next_steps(root, host, port, with_demo, db_name, image, serve=True),
        }
    )
    if with_demo:
        payload["demo_account"] = dev_host.DEMO_ACCOUNT
    emit_up(stdout, stderr, payload, json_output)
    try:
        with dev_container.terminate_as_interrupt():
            exit_code = dev_host.wait_process(process)
    except KeyboardInterrupt:
        cleanup_runtime_container(plan)
        if not json_output:
            stdout.write("[xadmin dev up] 已停止最小运行时\n")
        return 0
    cleanup_runtime_container(plan)
    if exit_code != 0:
        message = f"最小运行时进程退出码 {exit_code}：{shlex.join(command)}"
        write_problem_line(stderr, Problem(code="XADM-PKG-409", message=message))
        return 1
    return 0


def run_minimal_runtime(
    payload: dict[str, Any],
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    steps: list[dict[str, Any]],
    stdout: Any,
    stderr: Any,
    json_output: bool,
    *,
    options: dict[str, Any],
    db_name: str,
    no_serve: bool,
    dry_run: bool,
) -> int:
    """无宿主最小运行时编排：计划 → 启动容器 → 容器内数据库步骤 → 前台托管或退出。"""

    from devtools.services.xadmin_cli import dev_host

    image = resolve_runtime_image(options)
    name = str(options.get("container_name") or "").strip() or dev_container.derive_container_name(root)
    network = resolve_runtime_network(options)
    plan = build_runtime_plan(
        root=root, port=port, image=image, name=name, network=network, db_name=db_name, publish_port=not no_serve
    )
    payload["runtime"] = plan
    payload["command"] = plan["argv"]
    payload["url"] = f"http://127.0.0.1:{port}/"
    if dry_run:
        if no_serve:
            dev_host._set_status(steps, "serve", "skipped")
        payload["next_steps"] = runtime_next_steps(root, host, port, with_demo, db_name, image, serve=not no_serve)
        emit_up(stdout, stderr, payload, json_output)
        return 0
    if not docker_available():
        _mark_failure(steps, _first_pending_step(steps))
        problem = Problem(code="XADM-PKG-409", message=_docker_unavailable_message(image))
        return _fail(payload, problem, stdout, stderr, json_output)
    started, error = start_runtime_container(plan)
    if not started:
        cleanup_runtime_container(plan)
        _mark_failure(steps, _first_pending_step(steps))
        message = f"启动最小运行时容器失败：{error}；{_runtime_hint(image, network)}"
        return _fail(payload, Problem(code="XADM-PKG-409", message=message), stdout, stderr, json_output)
    step_problem = _run_container_steps(plan, steps, db_name, with_demo)
    if step_problem is not None:
        cleanup_runtime_container(plan)
        return _fail(payload, step_problem, stdout, stderr, json_output)
    if no_serve:
        cleanup_runtime_container(plan)
        dev_host._set_status(steps, "serve", "skipped")
        payload.update(dev_host._prepared_payload(root, host, port, with_demo, db_name, None, image))
        emit_up(stdout, stderr, payload, json_output)
        return 0
    return _serve_runtime(
        payload, plan, root, host, port, with_demo, db_name, steps, stdout, stderr, json_output, image
    )
