#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev <plugin_dir>``：本地调试运行时插件（校验 → 加载 → 观测，可选热重载）.

- 校验清单（``load_package_manifest`` + ``validate_package_manifest``）后用独立
  ``PluginRuntimeManager`` 注册 / 加载 / 启用，输出状态、扩展点贡献、服务与健康快照；
- ``--once``：只跑一次并退出（成功退出码 0 / 失败 1），``--json`` 输出单个合法 JSON
  （诊断与问题行走 stderr）；
- 非 ``--once``：单线程轮询插件目录文件变化（默认 0.5s），变化时调用 ``reload()`` 并
  输出事件；``--json`` 按行输出 JSONL（每个事件一行合法 JSON）；``KeyboardInterrupt``
  优雅退出（退出码 0），退出时从管理器移除插件、不残留线程与模块缓存；
- ``xadmin dev init [--dir <path>] [--force] [--preset core|standard|full]``：生成最小
  开发工作区（``config.yml`` / ``README.md`` / ``plugins/`` / ``plugins_runtime/``），
  目标目录非空且未加 ``--force`` 时返回 ``XADM-PKG-409`` 且不写任何文件；
- ``xadmin dev up [--dir <path>] [--port 8896] [--host 0.0.0.0] [--with-demo]
  [--no-serve] [--dry-run] [--isolated-db] [--db-name <name>] [--container]
  [--container-image <image>] [--container-network <net>] [--container-name <name>]
  [--runtime-image <image>] [--host-repo <path>]``：
  一键开发宿主（工作区补齐 → 可选独立开发库 → 迁移与内置种子 → 可选演示数据 → 启动最小宿主），
  ``--container`` 时把宿主进程放进独立 Docker 容器运行，实现见 ``dev_host.py`` / ``dev_container.py``；
  无宿主 ``manage.py`` 时自动走最小运行时（固定镜像容器 + ``docker exec``），实现见 ``dev_runtime.py``；
- ``xadmin dev clean [--dir <path>] [--db-name <name>] [--confirm <name>] [--dry-run]``：
  清理独立开发库（非 dry-run 必须 ``--confirm <db_name>`` 完全一致），实现见 ``dev_clean.py``。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from common.core.capability import list_capabilities
from common.core.modules import PRESETS
from common.core.package import (
    PackageManifest,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.core.plugin.permissions import PermissionPolicy
from common.plugin_sdk import PLUGIN_SDK_VERSION
from common.utils import get_logger
from devtools.services.plugin_runtime_store import problem_dict, safe_problem, snapshot_files
from devtools.services.xadmin_cli.dev_clean import run_dev_clean
from devtools.services.xadmin_cli.dev_container import DEFAULT_CONTAINER_IMAGE
from devtools.services.xadmin_cli.dev_host import DEFAULT_HOST, DEFAULT_PORT, run_dev_up
from devtools.services.xadmin_cli.dev_workspace import (
    DEFAULT_WORKSPACE_DIRNAME,
    _workspace_files,
    _write_workspace,
    workspace_next_steps,
)

logger = get_logger(__name__)

__all__ = ["DevSession", "register_dev_parser", "run_dev_command", "run_dev_init", "sleep_interval"]


def _workspace_problem(message: str, root: Path) -> Problem:
    return Problem(code="XADM-PKG-409", message=message, path=str(root))


def _emit_workspace(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool) -> None:
    problem_lines = _format_problem_lines(payload)
    if json_output:
        stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
    elif payload.get("ok"):
        lines = [
            f"[xadmin dev init] 工作区已生成：{payload['root']}（预设 {payload['preset']}）",
            "  文件：",
        ]
        lines.extend(f"    - {item}" for item in payload.get("files") or [])
        lines.append("下一步：")
        lines.extend(f"  {index}. {step}" for index, step in enumerate(payload.get("next_steps") or [], start=1))
        for line in lines:
            stdout.write(line)
    for line in problem_lines:
        stderr.write(line)


def run_dev_init(options: dict[str, Any], stdout: Any, stderr: Any) -> int:
    """``xadmin dev init``：生成最小开发工作区并输出文件清单与下一步提示。"""

    json_output = bool(options.get("json_output"))
    preset = str(options.get("preset") or "core")
    raw_dir = str(options.get("dir") or "").strip()
    root = (Path(raw_dir).expanduser() if raw_dir else Path.cwd() / DEFAULT_WORKSPACE_DIRNAME).resolve()
    files = _workspace_files(root, preset)
    problems: list[Problem] = []
    if root.exists() and not root.is_dir():
        problems.append(_workspace_problem(f"目标路径不是目录：{root}", root))
    elif root.is_dir() and any(root.iterdir()) and not options.get("force"):
        problems.append(_workspace_problem(f"目标目录非空：{root}（确认覆盖请加 --force）", root))
    else:
        try:
            _write_workspace(root, files)
        except OSError as exc:
            problems.append(_workspace_problem(f"写入工作区失败：{exc}", root))
    if problems:
        payload: dict[str, Any] = {
            "ok": False,
            "root": str(root),
            "preset": preset,
            "files": [],
            "next_steps": [],
            "problems": [problem_dict(item) for item in problems],
        }
        _emit_workspace(stdout, stderr, payload, json_output)
        return 1
    payload = {
        "ok": True,
        "root": str(root),
        "preset": preset,
        "files": list(files),
        "next_steps": workspace_next_steps(root, preset),
    }
    _emit_workspace(stdout, stderr, payload, json_output)
    return 0


def sleep_interval(interval: float) -> None:
    """等待下一次轮询（独立函数便于单测替换为可控事件）。"""

    threading.Event().wait(max(float(interval), 0.01))


def _default_manager() -> PluginRuntimeManager:
    """本地调试管理器：dev_mode 放行敏感扩展点，权限仍按清单声明 / 授权判定。"""

    return PluginRuntimeManager(permission_policy=PermissionPolicy(dev_mode=True))


class DevSession:
    """一次本地调试会话：独立 ``PluginRuntimeManager`` + 插件目录。"""

    def __init__(self, plugin_dir: Path, manager: PluginRuntimeManager | None = None) -> None:
        self.plugin_dir = Path(plugin_dir).expanduser()
        self.manager = manager or _default_manager()
        self.manifest: PackageManifest | None = None
        self.package_id = ""
        self.problems: list[Problem] = []

    def validate(self) -> PackageManifest | None:
        self.problems = []
        try:
            manifest = load_package_manifest(self.plugin_dir)
        except (PackageManifestError, OSError, ValueError) as exc:
            code = getattr(exc, "code", "") or "XADM-PKG-101"
            self.problems = [Problem(code=code, message=str(exc), path=str(self.plugin_dir))]
            return None
        problems = validate_package_manifest(
            manifest,
            host_version=host_version(),
            sdk_backend_version=PLUGIN_SDK_VERSION,
        )
        if problems:
            self.problems = [
                Problem(
                    code=item.code,
                    message=item.message,
                    package=item.package or manifest.id,
                    module=item.module,
                    path=item.path or str(self.plugin_dir),
                )
                for item in problems
            ]
            return None
        self.manifest = manifest
        self.package_id = manifest.id
        return manifest

    def _plugin_extensions(self) -> list[dict[str, Any]]:
        registry = self.manager.extension_registry
        items: list[dict[str, Any]] = []
        for spec in registry.list_points():
            for contribution in registry.list_contributions(spec.point_id):
                if contribution.package != self.package_id:
                    continue
                items.append(
                    {
                        "point_id": spec.point_id,
                        "contribution_id": contribution.contribution_id,
                        "version": contribution.version,
                        "priority": contribution.priority,
                        "metadata": dict(contribution.metadata),
                    }
                )
        return items

    def observe(self, manifest: PackageManifest, *, problems: list[Problem] | None = None) -> dict[str, Any]:
        package_id = manifest.id
        status = self.manager.get(package_id)
        status_dict = status.to_dict() if status is not None else None
        described = self.manager.describe(package_id) if status is not None else {}
        registered = dict(described.get("registered", {}))
        capabilities = sorted(name for name, record in list_capabilities().items() if record.package == package_id)
        entries = problems or []
        return {
            "ok": not entries,
            "plugin_dir": str(self.plugin_dir),
            "package_id": package_id,
            "name": manifest.name,
            "version": status.version if status is not None else manifest.version,
            "state": str(status.state) if status is not None else "unregistered",
            "enabled": bool(status is not None and status.state is PluginState.ENABLED),
            "status": status_dict,
            "registered": registered,
            "services": {"count": int(registered.get("services", 0))},
            "extensions": self._plugin_extensions(),
            "capabilities": capabilities,
            "health": self.manager.health(),
            "problems": [problem_dict(item) for item in entries],
        }

    def _invalid_payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "plugin_dir": str(self.plugin_dir),
            "package_id": self.package_id,
            "version": "",
            "state": "invalid",
            "enabled": False,
            "status": None,
            "registered": {},
            "services": {"count": 0},
            "extensions": [],
            "capabilities": [],
            "health": self.manager.health(),
            "problems": [problem_dict(item) for item in self.problems],
        }

    def _activate(self, manifest: PackageManifest) -> None:
        status = self.manager.get(manifest.id)
        if status is None:
            self.manager.register(manifest, metadata={"source": "xadmin-dev"})
        else:
            self.manager.update(manifest.id, manifest)
        status = self.manager.get(manifest.id)
        if status is None or status.state is PluginState.ENABLED:
            return
        if status.state is PluginState.DISCOVERED:
            self.manager.load(manifest.id)
            status = self.manager.get(manifest.id)
        if status is not None and status.state is not PluginState.ENABLED:
            self.manager.enable(manifest.id)

    def run_once(self) -> dict[str, Any]:
        manifest = self.validate()
        if manifest is None:
            return self._invalid_payload()
        try:
            self._activate(manifest)
        except Exception as exc:  # noqa: BLE001 调试工具：加载 / 启用失败转诊断输出
            problem = safe_problem(manifest.id, exc)
            return self.observe(manifest, problems=[problem])
        return self.observe(manifest)

    def reload(self) -> dict[str, Any]:
        manifest = self.validate()
        if manifest is None:
            return self._invalid_payload()
        if self.manager.get(manifest.id) is None:
            return self.run_once()
        try:
            self.manager.reload(manifest.id)
            status = self.manager.get(manifest.id)
            if status is not None and status.state is PluginState.DISCOVERED:
                self.manager.load(manifest.id)
                status = self.manager.get(manifest.id)
            if status is not None and status.state is not PluginState.ENABLED:
                self.manager.enable(manifest.id)
        except Exception as exc:  # noqa: BLE001 调试工具：热重载失败转诊断输出
            problem = safe_problem(manifest.id, exc)
            return self.observe(manifest, problems=[problem])
        return self.observe(manifest)

    def cleanup(self) -> None:
        if not self.package_id:
            return
        try:
            if self.manager.get(self.package_id) is not None:
                self.manager.remove(self.package_id)
        except Exception:  # noqa: BLE001 调试结束清理失败只记录，不影响退出码
            logger.warning("清理调试插件失败：%s", self.package_id, exc_info=True)


def _format_problem_lines(payload: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for item in payload.get("problems") or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "")
            message = str(item.get("message") or "")
            lines.append(f"[{code}] {message}" if code else message)
    return lines


def _human_lines(payload: dict[str, Any], event: str = "") -> list[str]:
    lines: list[str] = []
    if event:
        lines.append(f"--- {event} ---")
    package_id = payload.get("package_id") or "（未识别）"
    lines.append(f"[xadmin dev] {package_id} {payload.get('version') or ''}".rstrip())
    lines.append(f"  目录：{payload.get('plugin_dir')}")
    lines.append(f"  状态：{payload.get('state') or '-'}（启用：{'是' if payload.get('enabled') else '否'}）")
    lines.append(f"  登记计数：{payload.get('registered') or '-'}")
    extensions = payload.get("extensions") or []
    lines.append(f"  扩展贡献：{len(extensions)} 个")
    for item in extensions:
        lines.append(f"    - {item.get('point_id')} / {item.get('contribution_id')}（优先级 {item.get('priority')}）")
    lines.append(f"  能力：{', '.join(payload.get('capabilities') or []) or '（无）'}")
    return lines


def _emit_once(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool) -> None:
    problem_lines = _format_problem_lines(payload)
    if json_output:
        stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
        for line in problem_lines:
            stderr.write(line)
        return
    for line in _human_lines(payload):
        stdout.write(line)
    for line in problem_lines:
        stderr.write(line)


def _emit_event(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool, event: str) -> None:
    if json_output:
        event_payload = {**payload, "event": event}
        stdout.write(json.dumps(event_payload, ensure_ascii=False) + "\n")
    else:
        for line in _human_lines(payload, event=event):
            stdout.write(line)
    for line in _format_problem_lines(payload):
        stderr.write(line)


def _watch_loop(
    session: DevSession,
    stdout: Any,
    stderr: Any,
    *,
    json_output: bool,
    interval: float,
) -> int:
    payload = session.run_once()
    _emit_event(stdout, stderr, payload, json_output, event="initial")
    last_files = snapshot_files(session.plugin_dir)
    while True:
        try:
            sleep_interval(interval)
        except KeyboardInterrupt:
            return 0
        current = snapshot_files(session.plugin_dir)
        if current == last_files:
            continue
        last_files = current
        try:
            payload = session.reload()
        except KeyboardInterrupt:
            return 0
        _emit_event(stdout, stderr, payload, json_output, event="reload")


def run_dev_command(options: dict[str, Any], stdout: Any, stderr: Any) -> int:
    """``xadmin dev`` 入口：返回进程退出码（流式输出直接写 stdout / stderr）。"""

    if options.get("dev_init") or str(options.get("plugin_dir") or "") == "init":
        return run_dev_init(options, stdout, stderr)
    if str(options.get("plugin_dir") or "") == "up":
        return run_dev_up(options, stdout, stderr)
    if str(options.get("plugin_dir") or "") == "clean":
        return run_dev_clean(options, stdout, stderr)
    plugin_dir = Path(str(options.get("plugin_dir") or "")).expanduser()
    json_output = bool(options.get("json_output"))
    once = bool(options.get("once"))
    interval = float(options.get("interval") or 0.5)
    session = DevSession(plugin_dir)
    exit_code = 0
    try:
        if once:
            payload = session.run_once()
            _emit_once(stdout, stderr, payload, json_output)
            return 0 if payload.get("ok") else 1
        exit_code = _watch_loop(session, stdout, stderr, json_output=json_output, interval=interval)
        return exit_code
    except KeyboardInterrupt:
        return 0
    finally:
        session.cleanup()


def register_dev_parser(groups: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``xadmin`` 命令注册 ``dev`` 子命令。"""

    parser = groups.add_parser(
        "dev",
        help=(
            "本地调试运行时插件：校验清单→加载并输出状态 / 扩展点 / 服务 / health，监听目录变化热重载；"
            "xadmin dev init 生成最小开发工作区，xadmin dev up 一键准备并启动开发宿主"
        ),
    )
    parser.add_argument(
        "plugin_dir",
        help=(
            "插件目录（含 xadmin.json 与可选 plugin.py）；传 init 生成开发工作区，"
            "传 up 一键准备并启动开发宿主，传 clean 清理独立开发库"
        ),
    )
    parser.add_argument("--once", action="store_true", help="只校验并加载一次后退出（成功 0 / 失败 1）")
    parser.add_argument("--interval", type=float, default=0.5, help="非 --once 模式的轮询间隔秒（默认 0.5）")
    parser.add_argument("--dir", dest="dir", default=None, help="[init|up] 目标工作区目录（默认 ./xadmin-dev）")
    parser.add_argument(
        "--force",
        action="store_true",
        help="[init] 目标目录非空时仍写入生成文件（不删除目录中其他无关文件）",
    )
    parser.add_argument(
        "--preset",
        choices=PRESETS,
        default="core",
        help="[init|up] 写入 config.yml 的 MODULE_PRESET（默认 core）",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="[up] 宿主监听端口（默认 8896）")
    parser.add_argument("--host", default=DEFAULT_HOST, help="[up] 宿主监听地址（默认 0.0.0.0）")
    parser.add_argument(
        "--with-demo",
        action="store_true",
        dest="with_demo",
        help="[up] 同时装载演示数据（演示账号 admin/admin123）",
    )
    parser.add_argument(
        "--no-serve",
        action="store_true",
        dest="no_serve",
        help="[up] 只准备工作区与数据库，不启动宿主",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="[up] 只生成工作区与执行计划，不写库、不启动子进程",
    )
    parser.add_argument(
        "--isolated-db",
        action="store_true",
        dest="isolated_db",
        help="[up] 使用独立开发库（自动创建并迁移，不改动宿主当前库）",
    )
    parser.add_argument(
        "--db-name",
        dest="db_name",
        default=None,
        help="[up --isolated-db|clean] 独立开发库名（默认按工作区路径派生 xadmin_dev_<8 位 sha1>）",
    )
    parser.add_argument(
        "--confirm",
        dest="confirm",
        default=None,
        help="[clean] 危险操作确认：必须与目标独立开发库名完全一致",
    )
    parser.add_argument(
        "--container",
        action="store_true",
        dest="container",
        help="[up] 在独立 Docker 容器中运行宿主（默认本地子进程）",
    )
    parser.add_argument(
        "--container-image",
        dest="container_image",
        default=DEFAULT_CONTAINER_IMAGE,
        help=f"[up --container] 运行宿主的镜像（默认 {DEFAULT_CONTAINER_IMAGE}）",
    )
    parser.add_argument(
        "--container-network",
        dest="container_network",
        default="",
        help="[up --container] 容器网络（默认自动探测 xadmin-server_net；显式值原样传给 --network）",
    )
    parser.add_argument(
        "--container-name",
        dest="container_name",
        default=None,
        help="[up --container] 容器名（默认 xadmin-dev-<工作区路径派生 8 位 sha1>）",
    )
    parser.add_argument(
        "--runtime-image", dest="runtime_image", default=None, help="[up] 最小运行时镜像（默认环境变量/内置版本）"
    )
    parser.add_argument("--host-repo", dest="host_repo", default=None, help="[up] 显式指定宿主仓库目录（含 manage.py）")
    add_json_flag(parser)
