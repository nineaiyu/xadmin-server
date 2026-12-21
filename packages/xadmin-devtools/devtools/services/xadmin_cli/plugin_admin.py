#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin plugin list`` / ``xadmin plugin remove``：源码插件台账查询与安全卸载."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from common.core.package import Problem

from .output import CliResult, format_table, problem_to_dict, problems_to_error_lines
from .plugin_config import (
    PluginConfigError,
    disable_official_package,
    find_config,
    remove_apps,
    remove_enabled_modules,
)
from .plugin_ledger import (
    PluginLedgerError,
    changed_files,
    load_ledger,
    move_to_backup,
    save_ledger,
)
from .plugin_paths import PluginCommandError, resolve_client_dir, resolve_server_dir


def _problem(code: str, message: str, *, package: str = "", path: str = "") -> Problem:
    return Problem(code=code, message=message, package=package, path=path)


def _failure(package_id: str, problems: list[Problem], *, extra: dict[str, Any] | None = None) -> CliResult:
    payload: dict[str, Any] = {
        "ok": False,
        "package_id": package_id,
        "problems": [problem_to_dict(item) for item in problems],
        "error": problems[0].message if problems else "插件操作失败",
    }
    if extra:
        payload.update(extra)
    result = CliResult(payload=payload, exit_code=1)
    result.error_lines.extend(problems_to_error_lines(problems))
    return result


def run_plugin_list(options: dict[str, Any]) -> CliResult:
    """列出已安装源码插件台账。"""

    try:
        server_dir = resolve_server_dir(options)
        ledger = load_ledger(server_dir)
    except (PluginCommandError, PluginLedgerError) as exc:
        return _failure("", [_problem("XADM-PKG-001", str(exc))])
    plugins = [ledger["plugins"][key] for key in sorted(ledger["plugins"])]
    payload = {"ok": True, "plugins": plugins, "total": len(plugins), "problems": []}
    result = CliResult(payload=payload)
    if plugins:
        rows = [
            (
                str(item.get("id") or ""),
                str(item.get("version") or ""),
                str(item.get("kind") or ""),
                str(item.get("backend_path") or ""),
                str(item.get("frontend_path") or "-"),
            )
            for item in plugins
        ]
        result.lines.append(format_table(("ID", "版本", "类型", "后端路径", "前端路径"), rows))
    else:
        result.lines.append("未安装源码插件")
    return result


def _stub_manifest(manifest_path: Path) -> dict[str, Any]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {}
    payload = copy.deepcopy(data)
    frontend = payload.get("frontend")
    if isinstance(frontend, dict):
        for key in ("package", "i18n", "contributions", "extensions"):
            frontend[key] = ""
        frontend["mode"] = "bundled"
    modules = payload.get("modules")
    if isinstance(modules, list):
        for module in modules:
            if isinstance(module, dict):
                module.pop("frontend", None)
    return payload


def run_plugin_remove(options: dict[str, Any]) -> CliResult:
    """卸载源码插件：校验确认 + 本地修改检测 + 目录备份移出 + 配置收敛。"""

    package_id = str(options.get("package_id") or "").strip()
    if not package_id:
        return _failure("", [_problem("XADM-PKG-001", "缺少 package_id")])
    if str(options.get("confirm") or "").strip() != package_id:
        return _failure(
            package_id,
            [_problem("XADM-PKG-407", f"卸载需 --confirm {package_id} 精确确认", package=package_id)],
        )
    dry_run = bool(options.get("dry_run"))
    try:
        server_dir = resolve_server_dir(options)
        ledger = load_ledger(server_dir)
        record = ledger["plugins"].get(package_id)
        if not isinstance(record, dict):
            return _failure(
                package_id,
                [_problem("XADM-PKG-301", f"未找到已安装源码插件：{package_id}", package=package_id)],
            )
        frontend_rel = str(record.get("frontend_path") or "")
        client_dir = resolve_client_dir(options, server_dir, required=bool(frontend_rel))
        backend_dir = server_dir / str(record.get("backend_path") or f"plugins/{package_id}")
        frontend_dir = (client_dir / frontend_rel) if client_dir is not None and frontend_rel else None
        modified: list[str] = []
        modified.extend(f"backend:{item}" for item in changed_files(backend_dir, record.get("backend_files") or {}))
        if frontend_dir is not None:
            modified.extend(
                f"frontend:{item}" for item in changed_files(frontend_dir, record.get("frontend_files") or {})
            )
        if modified and not options.get("force"):
            return _failure(
                package_id,
                [
                    _problem(
                        "XADM-PKG-409",
                        f"插件 {package_id} 存在本地修改（{', '.join(modified[:5])}）；确认删除请加 --force",
                        package=package_id,
                    )
                ],
            )
        config_path = find_config(server_dir)
        plan = {
            "package_id": package_id,
            "backend_dir": str(backend_dir),
            "frontend_dir": str(frontend_dir) if frontend_dir else "",
            "config": str(config_path),
            "removed_files": modified,
            "dry_run": True,
        }
        if dry_run:
            payload = {"ok": True, **plan, "problems": []}
            result = CliResult(payload=payload)
            result.lines.append(f"[xadmin plugin remove] {package_id}（预览模式，未改动文件）")
            return result
        manifest_path = None
        manifest_rel = str(record.get("manifest_relative") or "")
        if record.get("kind") == "official" and manifest_rel:
            manifest_path = backend_dir / manifest_rel
        stub = _stub_manifest(manifest_path) if manifest_path is not None and manifest_path.is_file() else None
        backups: list[str] = []
        try:
            if backend_dir.exists():
                backups.append(
                    str(move_to_backup(backend_dir, server_dir=server_dir, name=f"remove-backend-{package_id}"))
                )
            if stub is not None and manifest_path is not None:
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(json.dumps(stub, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if frontend_dir is not None and frontend_dir.exists():
                backups.append(
                    str(move_to_backup(frontend_dir, server_dir=server_dir, name=f"remove-frontend-{package_id}"))
                )
            removed_apps: list[str] = []
            if record.get("kind") == "official":
                disable_official_package(config_path, package_id)
            else:
                removed_apps = remove_apps(config_path, [str(item) for item in record.get("apps") or []])
            removed_modules = remove_enabled_modules(config_path, [str(item) for item in record.get("modules") or []])
            ledger["plugins"].pop(package_id, None)
            save_ledger(server_dir, ledger)
        except (PluginConfigError, PluginLedgerError, OSError) as exc:
            return _failure(package_id, [_problem("XADM-PKG-001", str(exc), package=package_id)])
        payload = {
            "ok": True,
            "package_id": package_id,
            "backups": backups,
            "removed_apps": removed_apps,
            "removed_modules": removed_modules,
            "problems": [],
        }
        result = CliResult(payload=payload)
        result.lines.append(f"[xadmin plugin remove] 已卸载源码插件 {package_id}")
        for backup in backups:
            result.lines.append(f"  备份：{backup}")
        return result
    except (PluginCommandError, PluginConfigError, PluginLedgerError) as exc:
        return _failure(package_id, [_problem("XADM-PKG-001", str(exc), package=package_id)])


__all__ = ["run_plugin_list", "run_plugin_remove"]
