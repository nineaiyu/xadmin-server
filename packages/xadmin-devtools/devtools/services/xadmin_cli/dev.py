#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev <plugin_dir>``：本地调试运行时插件（校验 → 加载 → 观测，可选热重载）.

- 校验清单（``load_package_manifest`` + ``validate_package_manifest``）后用独立
  ``PluginRuntimeManager`` 注册 / 加载 / 启用，输出状态、扩展点贡献、服务与健康快照；
- ``--once``：只跑一次并退出（成功退出码 0 / 失败 1），``--json`` 输出单个合法 JSON
  （诊断与问题行走 stderr）；
- 非 ``--once``：单线程轮询插件目录文件变化（默认 0.5s），变化时调用 ``reload()`` 并
  输出事件；``--json`` 按行输出 JSONL（每个事件一行合法 JSON）；``KeyboardInterrupt``
  优雅退出（退出码 0），退出时从管理器移除插件、不残留线程与模块缓存。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from common.core.capability import list_capabilities
from common.core.package import (
    PackageManifest,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.core.plugin.lifecycle import PluginRuntimeManager, PluginState
from common.plugin_sdk import PLUGIN_SDK_VERSION
from common.utils import get_logger
from devtools.services.plugin_runtime_store import problem_dict, safe_problem, snapshot_files

logger = get_logger(__name__)

__all__ = ["DevSession", "register_dev_parser", "run_dev_command", "sleep_interval"]


def sleep_interval(interval: float) -> None:
    """等待下一次轮询（独立函数便于单测替换为可控事件）。"""

    threading.Event().wait(max(float(interval), 0.01))


def _default_manager() -> PluginRuntimeManager:
    return PluginRuntimeManager()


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
        help="本地调试运行时插件：校验清单→加载并输出状态 / 扩展点 / 服务 / health，监听目录变化热重载",
    )
    parser.add_argument("plugin_dir", help="插件目录（含 xadmin.json 与可选 plugin.py）")
    parser.add_argument("--once", action="store_true", help="只校验并加载一次后退出（成功 0 / 失败 1）")
    parser.add_argument("--interval", type=float, default=0.5, help="非 --once 模式的轮询间隔秒（默认 0.5）")
    add_json_flag(parser)
