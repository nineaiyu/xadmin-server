#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin dev clean``：清理 ``xadmin dev up --isolated-db`` 创建的独立开发库.

- 未指定 ``--db-name`` 时按工作区路径派生库名（与 ``dev up`` 同一算法）；
- ``--dry-run`` 只探测库是否存在并输出计划，不删除；
- 非 ``--dry-run`` 必须 ``--confirm <db_name>`` 且与目标库名完全一致，否则返回
  ``XADM-PKG-407``；
- 库名非法返回 ``XADM-PKG-430``；连接 / 删除失败返回 ``XADM-PKG-431`` 与退出码 1。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common.core.package import Problem
from devtools.services.plugin_runtime_store import problem_dict
from devtools.services.xadmin_cli import dev_host_db
from devtools.services.xadmin_cli.dev_workspace import DEFAULT_WORKSPACE_DIRNAME

__all__ = ["run_dev_clean"]


def _resolve_root(options: dict[str, Any]) -> Path:
    raw_dir = str(options.get("dir") or "").strip()
    return (Path(raw_dir).expanduser() if raw_dir else Path.cwd() / DEFAULT_WORKSPACE_DIRNAME).resolve()


def _clean_human_lines(payload: dict[str, Any]) -> list[str]:
    lines = [f"[xadmin dev clean] 数据库：{payload.get('database')}"]
    if payload.get("dry_run"):
        if payload.get("would_drop"):
            lines.append("  模式：dry-run（数据库存在，将删除；本次未删除）")
        else:
            lines.append("  模式：dry-run（数据库不存在或无需删除；本次未删除）")
    elif payload.get("dropped"):
        lines.append("  结果：已删除")
    elif payload.get("ok"):
        lines.append("  结果：数据库不存在（无需删除）")
    return lines


def _emit_clean(stdout: Any, stderr: Any, payload: dict[str, Any], json_output: bool) -> None:
    if json_output:
        stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for line in _clean_human_lines(payload):
            stdout.write(line + "\n")
    for item in payload.get("problems") or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "")
            message = str(item.get("message") or "")
            stderr.write(f"[{code}] {message}\n" if code else f"{message}\n")


def run_dev_clean(options: dict[str, Any], stdout: Any, stderr: Any) -> int:
    """``xadmin dev clean``：校验确认参数后删除独立开发库（幂等）。"""

    json_output = bool(options.get("json_output"))
    dry_run = bool(options.get("dry_run"))
    root = _resolve_root(options)
    requested = str(options.get("db_name") or "").strip()
    db_name = requested or dev_host_db.derive_db_name(root)
    payload: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "root": str(root),
        "database": db_name,
        "db_name": db_name,
        "dropped": False,
        "problems": [],
    }
    problems: list[Problem] = []
    validation = dev_host_db.validate_db_name(db_name)
    if validation:
        problems.append(Problem(code="XADM-PKG-430", message=validation))
    elif not dry_run:
        confirm = options.get("confirm")
        if (str(confirm) if confirm is not None else "") != db_name:
            message = f"危险操作需要 --confirm {db_name} 与目标库名完全一致（当前：{confirm if confirm else '未提供'}）"
            problems.append(Problem(code="XADM-PKG-407", message=message))
    if problems:
        payload.update({"ok": False, "problems": [problem_dict(item) for item in problems]})
        _emit_clean(stdout, stderr, payload, json_output)
        return 1
    result = dev_host_db.drop_isolated_database(db_name, dry_run=dry_run)
    if result.error:
        problem = Problem(code="XADM-PKG-431", message=result.error)
        payload.update({"ok": False, "dropped": False, "problems": [problem_dict(problem)]})
        _emit_clean(stdout, stderr, payload, json_output)
        return 1
    payload["dropped"] = result.dropped
    payload["exists"] = result.exists
    if dry_run:
        payload["would_drop"] = bool(result.exists)
    _emit_clean(stdout, stderr, payload, json_output)
    return 0
