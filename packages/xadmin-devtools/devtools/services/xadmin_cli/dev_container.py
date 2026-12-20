#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev up --container``：把开发宿主放进独立 Docker 容器运行.

- 数据库步骤（migrate / load_init_json / seed_demo_all）仍在宿主当前进程执行，
  容器只承载 ``runserver``（经镜像默认入口转发为 ``python manage.py runserver``）；
- 容器挂载宿主仓库根到 ``/data/xadmin-server``（可读写）与工作区到
  ``/data/xadmin-workspace``，注入运行时目录 / 进程角色 / 独立库配置覆盖；
- 默认自动探测 ``xadmin-server_net`` 网络（存在才加 ``--network``），显式
  ``--container-network`` 原样传给 ``--network``；
- 前台等待 docker 客户端进程退出，``KeyboardInterrupt`` 时 ``docker stop -t 5 <name>``。
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services.plugin_runtime_store import problem_dict
from devtools.services.xadmin_cli.dev_host_db import DB_NAME_ENV, derive_db_name

__all__ = [
    "CONTAINER_RUNTIME_DIR",
    "DEFAULT_CONTAINER_NETWORK",
    "default_container_image",
    "apply_db_init_failure",
    "attach_plan",
    "build_container_plan",
    "container_cli_flags",
    "container_settings",
    "derive_container_name",
    "docker_network_exists",
    "emit_up",
    "human_up_lines",
    "plan_for_workspace",
    "resolve_container_network",
    "serve_container",
    "stop_container",
    "terminate_as_interrupt",
    "up_warnings",
    "write_problem_line",
]

DEFAULT_CONTAINER_NETWORK = "xadmin-server_net"
CONTAINER_NAME_PREFIX = "xadmin-dev-"
MANAGE_MOUNT_TARGET = "/data/xadmin-server"
WORKSPACE_MOUNT_TARGET = "/data/xadmin-workspace"
CONTAINER_RUNTIME_DIR = f"{WORKSPACE_MOUNT_TARGET}/plugins_runtime"
STOP_TIMEOUT_SECONDS = "5"


def default_container_image() -> str:
    """默认容器镜像：与宿主版本对齐的 ``nineaiyu/xadmin-server:<宿主版本>``（本地镜像显式覆盖）。"""

    from devtools.services.xadmin_cli.dev_runtime import default_runtime_image

    return default_runtime_image()


def exec_argv(name: str, *args: str) -> list[str]:
    return ["docker", "exec", name, "python", *args]


def manage_argv(name: str, *args: str) -> list[str]:
    return exec_argv(name, "manage.py", *args)


def derive_container_name(root: Path) -> str:
    """按工作区路径派生默认容器名（``xadmin-dev-<8 位 sha1>``）。"""

    return f"{CONTAINER_NAME_PREFIX}{derive_db_name(root)[-8:]}"


def docker_network_exists(name: str) -> bool:
    """探测 Docker 网络是否存在（docker CLI 不可用 / 超时按不存在处理）。"""

    try:
        result = subprocess.run(
            ["docker", "network", "inspect", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def resolve_container_network(requested: str) -> str:
    """解析容器网络：显式值原样使用；为空时自动探测默认开发栈网络。"""

    text = str(requested or "").strip()
    if text:
        return text
    return DEFAULT_CONTAINER_NETWORK if docker_network_exists(DEFAULT_CONTAINER_NETWORK) else ""


def _config_overrides(db_name: str, existing: str | None) -> str:
    from devtools.services.xadmin_cli import dev_host

    updates = {DB_NAME_ENV: db_name} if db_name else {}
    if not updates and not existing:
        return ""
    merged = dev_host._merge_config_overrides(existing, updates)
    return "" if merged == "{}" else merged


def build_container_plan(
    *,
    root: Path,
    manage_dir: Path,
    port: int,
    db_name: str = "",
    image: str = "",
    name: str = "",
    network: str = "",
    host_overrides: str | None = None,
) -> dict[str, Any]:
    """生成容器运行计划（payload 展示与 docker argv 共用同一份数据）。"""

    from devtools.services.xadmin_cli import dev_host

    image = str(image or "").strip() or default_container_image()
    existing = host_overrides if host_overrides is not None else os.environ.get(dev_host.CONFIG_OVERRIDES_ENV)
    env_map: dict[str, str] = {
        dev_host.RUNTIME_DIR_ENV: CONTAINER_RUNTIME_DIR,
        dev_host.PROCESS_ROLE_ENV: dev_host.SERVE_ROLE,
    }
    if db_name:
        env_map[DB_NAME_ENV] = db_name
    overrides = _config_overrides(db_name, existing)
    if overrides:
        env_map[dev_host.CONFIG_OVERRIDES_ENV] = overrides
    mounts = [f"{manage_dir}:{MANAGE_MOUNT_TARGET}", f"{root}:{WORKSPACE_MOUNT_TARGET}"]
    argv: list[str] = ["docker", "run", "--rm", "--name", name, "--add-host=host.docker.internal:host-gateway"]
    if network:
        argv.extend(["--network", network])
    argv.extend(["-p", f"{port}:{port}"])
    for mount in mounts:
        argv.extend(["-v", mount])
    for key, value in env_map.items():
        argv.extend(["-e", f"{key}={value}"])
    argv.extend([image, "runserver", f"0.0.0.0:{port}", "--noreload"])
    return {
        "enabled": True,
        "image": image,
        "name": name,
        "network": network,
        "argv": argv,
        "mounts": mounts,
        "env": env_map,
    }


def plan_for_workspace(
    root: Path,
    port: int,
    db_name: str = "",
    *,
    image: str = "",
    name: str = "",
    network: str = "",
    manage_py: Path | None = None,
) -> dict[str, Any]:
    """按工作区与当前宿主目录生成容器计划（找不到 manage.py 时退回当前目录）。"""

    from devtools.services.xadmin_cli import dev_host

    target = manage_py if manage_py is not None else dev_host.locate_manage_py()
    manage_dir = Path(target).parent if target is not None else Path.cwd()
    return build_container_plan(
        root=root,
        manage_dir=manage_dir,
        port=port,
        db_name=db_name,
        image=image,
        name=name,
        network=network,
    )


def container_settings(options: dict[str, Any], root: Path) -> dict[str, str] | None:
    """从 CLI 选项解析容器配置（未启用返回 None）。"""

    if not bool(options.get("container")):
        return None
    image = str(options.get("container_image") or "").strip() or default_container_image()
    name = str(options.get("container_name") or "").strip() or derive_container_name(root)
    network = resolve_container_network(str(options.get("container_network") or ""))
    return {"image": image, "name": name, "network": network}


def container_cli_flags(container: dict[str, str] | None) -> list[str]:
    """把容器配置还原为 CLI 参数（用于下一步提示命令）。"""

    if not container:
        return []
    flags = ["--container", "--container-image", container["image"]]
    if container.get("name"):
        flags.extend(["--container-name", container["name"]])
    if container.get("network"):
        flags.extend(["--container-network", container["network"]])
    return flags


def attach_plan(
    payload: dict[str, Any],
    root: Path,
    port: int,
    db_name: str,
    container: dict[str, str] | None,
) -> None:
    """把容器计划与启动命令写入载荷（未启用容器时不做任何事）。"""

    if not container:
        return
    plan = plan_for_workspace(
        root,
        port,
        db_name,
        image=container["image"],
        name=container["name"],
        network=container["network"],
    )
    payload["container"] = plan
    payload["command"] = plan["argv"]
    payload["url"] = f"http://127.0.0.1:{port}/"


def human_up_lines(payload: dict[str, Any]) -> list[str]:
    """``xadmin dev up`` 人类可读输出行。"""

    lines = [
        f"[xadmin dev up] 工作区：{payload.get('root')}（预设 {payload.get('preset')}）",
        "  步骤：",
    ]
    for step in payload.get("steps") or []:
        lines.append(f"    - {step.get('name')}：{step.get('status')}")
    for warning in payload.get("warnings") or []:
        lines.append(f"  警告：{warning}")
    if payload.get("isolated_db"):
        lines.append(f"  独立开发库：{payload.get('database')}")
    container = payload.get("container")
    if isinstance(container, dict) and container.get("enabled"):
        lines.append(f"  容器：{container.get('name')}（镜像 {container.get('image')}）")
        if container.get("network"):
            lines.append(f"  容器网络：{container.get('network')}")
    runtime = payload.get("runtime")
    if isinstance(runtime, dict) and runtime.get("enabled"):
        lines.append(f"  最小运行时：{runtime.get('name')}（镜像 {runtime.get('image')}）")
        if runtime.get("network"):
            lines.append(f"  运行时网络：{runtime.get('network')}")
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


def write_problem_line(stderr: Any, problem: Problem) -> None:
    """写单行问题诊断到 stderr。"""

    stderr.write(f"[{problem.code}] {problem.message}\n")


def up_warnings(isolated_db: bool) -> list[str]:
    """``dev up`` 未隔离库告警（默认直接改写当前数据库）。"""

    if isolated_db:
        return []
    return [
        "未指定 --isolated-db：将直接改写当前数据库（执行 migrate / load_init_json；--dry-run 本次不执行）；"
        "如需隔离请加 --isolated-db"
    ]


def apply_db_init_failure(payload: dict[str, Any], steps: list[dict[str, Any]], error: str) -> None:
    """独立开发库创建失败：标记 database 错误、后续步骤 skipped 并写入 ``XADM-PKG-431``。"""

    for step in steps:
        name = str(step.get("name") or "")
        if name == "database":
            step["status"] = "error"
        elif name != "workspace":
            step["status"] = "skipped"
    payload["ok"] = False
    payload["problems"] = [problem_dict(Problem(code="XADM-PKG-431", message=error))]


def emit_up(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool) -> None:
    """按 ``--json`` / 人类可读格式输出 dev up 载荷与问题。"""

    if json_output:
        stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for line in human_up_lines(payload):
            stdout.write(line + "\n")
    for item in payload.get("problems") or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "")
            message = str(item.get("message") or "")
            stderr.write(f"[{code}] {message}\n" if code else f"{message}\n")


@contextmanager
def terminate_as_interrupt() -> Iterator[None]:
    """把 SIGTERM 转为 KeyboardInterrupt，让前台托管退出时执行容器清理。"""

    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGTERM)

    def _handler(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def stop_container(name: str) -> None:
    """停止并移除容器（``docker stop -t 5``）；失败只忽略，不影响退出码。"""

    try:
        subprocess.run(
            ["docker", "stop", "-t", STOP_TIMEOUT_SECONDS, name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return


def _hint(image: str, network: str) -> str:
    return f"请检查 DOCKER_HOST、镜像 {image} 是否存在（docker pull {image}）与网络 {network or '默认'}"


def _emit_container_problem(
    payload: dict[str, Any],
    steps: list[dict[str, Any]],
    problem: Problem,
    stdout: Any,
    stderr: Any,
    json_output: bool,
) -> int:
    from devtools.services.xadmin_cli import dev_host

    dev_host._set_status(steps, "serve", "error")
    payload.update({"ok": False, "problems": [problem_dict(problem)]})
    emit_up(stdout, stderr, payload, json_output)
    return 1


def serve_container(
    payload: dict[str, Any],
    root: Path,
    host: str,
    port: int,
    with_demo: bool,
    steps: list[dict[str, Any]],
    stdout: Any,
    stderr: Any,
    json_output: bool,
    container: dict[str, str],
    manage_py: Path | None = None,
) -> int:
    """启动容器承载的开发宿主，前台等待退出；中断时 ``docker stop``。"""

    from devtools.services.xadmin_cli import dev_host

    image = container["image"]
    name = container["name"]
    network = container["network"]
    if manage_py is None:
        manage_py = dev_host.locate_manage_py()
    if manage_py is None:
        problem = Problem(
            code="XADM-PKG-432",
            message=(
                "未找到宿主 manage.py（请在 xadmin-server 目录执行，"
                f"或手动运行 docker run 挂载源码后执行 runserver 0.0.0.0:{port} --noreload）"
            ),
        )
        return _emit_container_problem(payload, steps, problem, stdout, stderr, json_output)
    plan = build_container_plan(
        root=root,
        manage_dir=manage_py.parent,
        port=port,
        db_name=str(payload.get("database") or ""),
        image=image,
        name=name,
        network=network,
    )
    command = list(plan["argv"])
    try:
        process = dev_host.spawn_process(command, env=dict(os.environ), cwd=str(manage_py.parent))
    except FileNotFoundError as exc:
        message = f"未找到 docker CLI（{exc}）：{_hint(image, network)}"
        problem = Problem(code="XADM-PKG-433", message=message)
        return _emit_container_problem(payload, steps, problem, stdout, stderr, json_output)
    except OSError as exc:
        message = f"启动容器失败：{exc}；{_hint(image, network)}"
        problem = Problem(code="XADM-PKG-434", message=message)
        return _emit_container_problem(payload, steps, problem, stdout, stderr, json_output)
    dev_host._set_status(steps, "serve", "running")
    payload.update(
        {
            "ok": True,
            "serving": True,
            "command": command,
            "url": f"http://127.0.0.1:{port}/",
            "container": plan,
            "next_steps": dev_host._up_next_steps(
                root, host, port, with_demo, serve=True, db_name=str(payload.get("database") or ""), container=container
            ),
        }
    )
    if with_demo:
        payload["demo_account"] = dev_host.DEMO_ACCOUNT
    emit_up(stdout, stderr, payload, json_output)
    try:
        exit_code = dev_host.wait_process(process)
    except KeyboardInterrupt:
        stop_container(name)
        if not json_output:
            stdout.write("[xadmin dev up] 已停止容器\n")
        return 0
    if exit_code != 0:
        message = f"容器进程退出码 {exit_code}：{shlex.join(command)}；{_hint(image, network)}"
        write_problem_line(stderr, Problem(code="XADM-PKG-436", message=message))
        return 1
    return 0
