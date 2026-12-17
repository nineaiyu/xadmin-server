#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime ...`` 动作实现：运行时插件列表 / 状态 / 健康 / 启停 / 重载 / 安装升级.

只通过 :class:`devtools.services.plugin_runtime_host.RuntimePluginHost` 读写运行时目录与
状态文件，不访问数据库。``--json`` 时 stdout 只输出单个合法 JSON，错误与问题码走 stderr；
``list`` 为只读命令（不改状态文件、不加载插件）。

问题码（与统一包协议一致）：``XADM-PKG-301`` 未找到插件、``XADM-PKG-409`` 操作失败 /
目标冲突、``XADM-PKG-401/402/403`` 归档校验失败、``XADM-PKG-203/206/207`` 依赖或兼容问题。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from devtools.services.plugin_runtime_host import RuntimePluginHost

from .output import CliResult, format_problem, format_table, problem_to_dict

__all__ = ["run_runtime_command"]


def _host(options: dict[str, Any]) -> RuntimePluginHost:
    raw = str(options.get("dir") or "").strip()
    return RuntimePluginHost(raw or None)


def _problem_lines(problems: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in problems:
        code = str(item.get("code") or "")
        message = str(item.get("message") or "")
        extras: list[str] = []
        for key in ("package", "module", "path"):
            value = item.get(key)
            if value:
                extras.append(f"{key}={value}")
        suffix = f"（{'，'.join(extras)}）" if extras else ""
        lines.append(f"[{code}] {message}{suffix}" if code else f"{message}{suffix}")
    return lines


def _error_lines(data: dict[str, Any]) -> list[str]:
    problems = data.get("problems") or []
    lines = _problem_lines([item for item in problems if isinstance(item, dict)])
    error = str(data.get("error") or "")
    if error and not any(error in line for line in lines):
        lines.insert(0, error)
    return lines


def _plugin_table(plugins: list[dict[str, Any]]) -> str:
    columns = ("ID", "版本", "状态", "启用", "可用", "路径", "错误")
    rows = [
        (
            str(item.get("id") or ""),
            str(item.get("version") or "-"),
            str(item.get("state") or "-"),
            "是" if item.get("enabled") else "否",
            "是" if item.get("available") else "否",
            str(item.get("path") or "-"),
            str(item.get("error") or "-"),
        )
        for item in plugins
    ]
    return format_table(columns, rows)


def run_list(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    plugins = host.list_plugins()
    problems = [problem_to_dict(item) for item in host.problems]
    payload = {
        "ok": not problems,
        "dir": str(host.root),
        "order": list(host.order),
        "plugins": plugins,
        "problems": problems,
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(_problem_lines(problems))
    if options.get("json_output"):
        return result
    result.lines.append(f"[xadmin runtime list] 目录：{host.root}")
    if plugins:
        result.lines.append(_plugin_table(plugins))
        result.lines.append(f"加载顺序：{', '.join(host.order) or '（无）'}")
    else:
        result.lines.append("未发现运行时插件（每个子目录需包含 xadmin.json）")
    return result


def _status_lines(data: dict[str, Any]) -> list[str]:
    plugin = data.get("plugin") or {}
    registered = data.get("registered") or {}
    extensions = data.get("extensions") or []
    lines = [
        f"[xadmin runtime status] {data.get('id')}",
        f"  名称：{data.get('name') or '-'}",
        f"  版本：{data.get('version') or '-'}",
        f"  类型：{data.get('kind') or '-'}",
        f"  路径：{data.get('path') or '-'}",
        f"  状态：{data.get('state') or '-'}（启用：{'是' if data.get('enabled') else '否'}）",
        f"  可用：{'是' if data.get('available') else '否'}",
        f"  错误：{data.get('error') or '-'}",
        f"  登记计数：{registered or '-'}",
        f"  扩展贡献：{len(extensions)} 个",
    ]
    for item in extensions:
        lines.append(f"    - {item.get('point_id')} / {item.get('contribution_id')}（优先级 {item.get('priority')}）")
    if plugin and plugin.get("error") and not data.get("error"):
        lines.append(f"  插件错误：{plugin['error']}")
    return lines


def run_status(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    plugin_id = str(options.get("plugin_id") or "")
    data = host.status(plugin_id)
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(_error_lines(data))
    if not options.get("json_output") and ok:
        result.lines.extend(_status_lines(data))
    return result


def _health_lines(data: dict[str, Any]) -> list[str]:
    counts = data.get("counts") or {}
    lines = [
        f"[xadmin runtime health] 目录：{data.get('root')}（轮询：{'是' if data.get('watching') else '否'}）",
        "  插件：总数 {total}，可用 {available}，启用 {enabled}，错误 {errors}".format(
            total=counts.get("total", 0),
            available=counts.get("available", 0),
            enabled=counts.get("enabled", 0),
            errors=counts.get("errors", 0),
        ),
        f"  顺序：{', '.join(data.get('order') or []) or '（无）'}",
    ]
    manager = data.get("manager") or {}
    manager_counts = manager.get("counts") or {}
    lines.append(f"  管理器插件数：{manager_counts.get('total', 0)}")
    watcher = data.get("watcher") or {}
    interval = watcher.get("interval")
    lines.append(
        f"  轮询统计：间隔 {f'{interval}s' if interval is not None else '-'}，"
        f"polls {watcher.get('polls', 0)}，变化 {watcher.get('changes', 0)}，"
        f"重载 {watcher.get('reloads', 0)}，同步 {watcher.get('syncs', 0)}，"
        f"失败 {watcher.get('failures', 0)}"
    )
    return lines


def run_health(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    data = host.health()
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(_error_lines(data))
    for plugin in data.get("plugins") or []:
        if plugin.get("error"):
            result.error_lines.append(f"[{plugin.get('id')}] {plugin.get('error')}")
    if not options.get("json_output"):
        result.lines.extend(_health_lines(data))
    return result


def _operation_result(data: dict[str, Any], json_output: bool) -> CliResult:
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(_error_lines(data))
    if not json_output and ok:
        plugin = data.get("plugin") or {}
        result.lines.append(
            f"[xadmin runtime {data.get('action')}] {data.get('id')}：状态 {plugin.get('state', '-')}"
            f"（启用：{'是' if plugin.get('enabled') else '否'}，版本 {plugin.get('version', '-')}）"
        )
    return result


def _run_lifecycle(action: str, options: dict[str, Any]) -> CliResult:
    host = _host(options)
    plugin_id = str(options.get("plugin_id") or "")
    handler: Callable[[str], dict[str, Any]] = getattr(host, action)
    return _operation_result(handler(plugin_id), bool(options.get("json_output")))


def run_enable(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("enable", options)


def run_disable(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("disable", options)


def run_reload(options: dict[str, Any]) -> CliResult:
    return _run_lifecycle("reload", options)


def _key_path(options: dict[str, Any]) -> Path | None:
    raw = str(options.get("key") or "").strip()
    return Path(raw) if raw else None


def _archive_result(action: str, data: dict[str, Any], json_output: bool) -> CliResult:
    ok = bool(data.get("ok"))
    result = CliResult(payload=data, exit_code=0 if ok else 1)
    result.error_lines.extend(_error_lines(data))
    if not json_output and ok:
        plugin = data.get("plugin") or {}
        result.lines.append(
            f"[xadmin runtime {action}] {data.get('package_id')} {data.get('version')} → {data.get('path')}"
        )
        result.lines.append(f"  启用：{'是' if plugin.get('enabled') else '否'}")
        if not plugin.get("enabled"):
            result.lines.append(f"  下一步：python manage.py xadmin runtime enable {data.get('package_id')}")
    return result


def run_install(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    data = host.install_archive(
        str(options.get("archive") or ""),
        enable=bool(options.get("enable")),
        overwrite=bool(options.get("force")),
        key_path=_key_path(options),
    )
    return _archive_result("install", data, bool(options.get("json_output")))


def run_upgrade(options: dict[str, Any]) -> CliResult:
    host = _host(options)
    data = host.upgrade_archive(
        str(options.get("archive") or ""),
        key_path=_key_path(options),
    )
    return _archive_result("upgrade", data, bool(options.get("json_output")))


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "status": run_status,
    "health": run_health,
    "enable": run_enable,
    "disable": run_disable,
    "reload": run_reload,
    "install": run_install,
    "upgrade": run_upgrade,
}


def run_runtime_command(action: str, options: dict[str, Any]) -> CliResult:
    """按 action 分发 ``runtime`` 子命令并返回统一结果对象。"""

    handler = _HANDLERS.get(action)
    if handler is None:
        from common.core.package import Problem

        problem = Problem(code="XADM-PKG-001", message=f"未知子命令：{action}")
        return CliResult(
            payload={"ok": False, "problems": [problem_to_dict(problem)]},
            error_lines=[format_problem(problem)],
            exit_code=2,
        )
    return handler(options)
