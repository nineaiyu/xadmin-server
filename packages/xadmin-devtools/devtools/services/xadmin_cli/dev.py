#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev <plugin_dir>``：本地调试运行时插件（校验 → 加载 → 观测，可选热重载）.

- 校验清单（``load_package_manifest`` + ``validate_package_manifest``）后用独立
  ``PluginRuntimeManager`` 注册 / 加载 / 启用，输出状态、扩展点贡献、服务与健康快照；
- ``xadmin dev [--policy dev|strict] <plugin_dir>``：默认 ``dev`` 策略（``dev_mode=True`` 宽松调试）；
  ``strict`` 按生产托管严格策略预检（强制信任 / 授权 fail-closed、敏感扩展点需宿主 opt-in），
  输出带 ``policy`` / ``policy_note`` / ``strict_warnings``，成功输出注明本次策略；
- ``--once``：只跑一次并退出（成功退出码 0 / 失败 1），``--json`` 输出单个合法 JSON
  （诊断与问题行走 stderr）；
- 非 ``--once``：单线程轮询插件目录文件变化（默认 0.5s），变化时调用 ``reload()`` 并
  输出事件；``--json`` 按行输出 JSONL（每个事件一行合法 JSON）；``KeyboardInterrupt``
  优雅退出（退出码 0），退出时从管理器移除插件、不残留线程与模块缓存；
- ``xadmin dev init [--dir <path>] [--force] [--preset core|standard|full]``：生成最小
  开发工作区（``config.yml`` / ``README.md`` / ``plugins/`` / ``plugins_runtime/``），
  目标目录非空且未加 ``--force`` 时返回 ``XADM-PKG-429`` 且不写任何文件；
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
from devtools.services.xadmin_cli import dev_policy
from devtools.services.xadmin_cli.dev_clean import run_dev_clean
from devtools.services.xadmin_cli.dev_cli import register_dev_parser
from devtools.services.xadmin_cli.dev_host import run_dev_up
from devtools.services.xadmin_cli.dev_policy import POLICY_CHOICES, POLICY_DEV, POLICY_NOTES
from devtools.services.xadmin_cli.dev_workspace import run_dev_init

logger = get_logger(__name__)

POLICY_STRICT = dev_policy.POLICY_STRICT
_SUBCOMMANDS = frozenset({"init", "up", "clean"})

__all__ = [
    "DevSession",
    "POLICY_DEV",
    "POLICY_STRICT",
    "register_dev_parser",
    "run_dev_command",
    "run_dev_init",
    "sleep_interval",
]

# 兼容旧内部引用：策略实现集中在 dev_policy.py
_resolve_policy = dev_policy.resolve_policy
_default_manager = dev_policy.default_manager
_strict_warnings = dev_policy.strict_warnings


def sleep_interval(interval: float) -> None:
    """等待下一次轮询（独立函数便于单测替换为可控事件）。"""

    threading.Event().wait(max(float(interval), 0.01))


class DevSession:
    """一次本地调试会话：独立 ``PluginRuntimeManager`` + 插件目录。"""

    def __init__(
        self,
        plugin_dir: Path,
        manager: PluginRuntimeManager | None = None,
        *,
        policy: str = POLICY_DEV,
    ) -> None:
        self.plugin_dir = Path(plugin_dir).expanduser()
        self.policy = policy if policy in POLICY_CHOICES else POLICY_DEV
        self.manager = manager or _default_manager(self.policy)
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
        extensions = self._plugin_extensions()
        return {
            "ok": not entries,
            "plugin_dir": str(self.plugin_dir),
            "package_id": package_id,
            "name": manifest.name,
            "version": status.version if status is not None else manifest.version,
            "state": str(status.state) if status is not None else "unregistered",
            "enabled": bool(status is not None and status.state is PluginState.ENABLED),
            "status": status_dict,
            "policy": self.policy,
            "policy_note": POLICY_NOTES[self.policy],
            "strict_warnings": _strict_warnings(manifest, extensions, self.manager.permission_policy),
            "registered": registered,
            "services": {"count": int(registered.get("services", 0))},
            "extensions": extensions,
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
            "policy": self.policy,
            "policy_note": POLICY_NOTES[self.policy],
            "strict_warnings": [],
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
    policy = payload.get("policy") or POLICY_DEV
    lines.append(f"  策略：{policy}（{payload.get('policy_note') or POLICY_NOTES.get(policy, '')}）")
    lines.append(f"  状态：{payload.get('state') or '-'}（启用：{'是' if payload.get('enabled') else '否'}）")
    lines.append(f"  登记计数：{payload.get('registered') or '-'}")
    extensions = payload.get("extensions") or []
    lines.append(f"  扩展贡献：{len(extensions)} 个")
    for item in extensions:
        lines.append(f"    - {item.get('point_id')} / {item.get('contribution_id')}（优先级 {item.get('priority')}）")
    lines.append(f"  能力：{', '.join(payload.get('capabilities') or []) or '（无）'}")
    warnings = payload.get("strict_warnings") or []
    if warnings:
        lines.append("  严格策略差异（告警）：")
        lines.extend(f"    - {warning}" for warning in warnings)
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


def _dev_subcommand(raw: str) -> str:
    """位置参数魔值判定：仅当不是真实存在的目录且等于 init/up/clean 时当子命令。"""

    text = str(raw or "").strip()
    if text in _SUBCOMMANDS and not Path(text).expanduser().is_dir():
        return text
    return ""


def run_dev_command(options: dict[str, Any], stdout: Any, stderr: Any) -> int:
    """``xadmin dev`` 入口：返回进程退出码（流式输出直接写 stdout / stderr）。"""

    raw_plugin = str(options.get("plugin_dir") or "")
    subcommand = str(options.get("dev_command") or "")
    if subcommand not in _SUBCOMMANDS:
        subcommand = "init" if options.get("dev_init") else _dev_subcommand(raw_plugin)
    if subcommand == "init":
        return run_dev_init(options, stdout, stderr)
    if subcommand == "up":
        return run_dev_up(options, stdout, stderr)
    if subcommand == "clean":
        return run_dev_clean(options, stdout, stderr)
    plugin_dir = Path(raw_plugin).expanduser()
    json_output = bool(options.get("json_output"))
    once = bool(options.get("once"))
    interval = float(options.get("interval") or 0.5)
    session = DevSession(plugin_dir, policy=_resolve_policy(options))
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
