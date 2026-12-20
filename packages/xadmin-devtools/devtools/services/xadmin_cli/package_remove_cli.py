#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package remove`` 载荷与人类可读输出（``package_lifecycle`` 按行数门禁拆分）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from common.core.package import Problem

from .output import CliResult, format_problem, problem_to_dict


def remove_payload(
    package_id: str,
    dry_run: bool,
    apps: list[str],
    removed: list[str],
    problems: list[Problem],
) -> dict[str, Any]:
    return {
        "ok": not problems,
        "package_id": package_id,
        "dry_run": dry_run,
        "apps": apps,
        "removed_from_config": removed,
        "retained_data": True,
        "problems": [problem_to_dict(problem) for problem in problems],
    }


def remove_failure(
    package_id: str,
    dry_run: bool,
    problem: Problem,
    apps: list[str] | None = None,
    removed: list[str] | None = None,
) -> CliResult:
    payload = remove_payload(package_id, dry_run, list(apps or []), list(removed or []), [problem])
    return CliResult(payload=payload, error_lines=[format_problem(problem)], exit_code=1)


def remove_lines(payload: dict[str, Any], config_path: Path) -> list[str]:
    mode = "dry-run（未写盘）" if payload["dry_run"] else "执行"
    lines = [f"[xadmin package remove] {payload['package_id']}（{mode}）"]
    lines.append(f"APPS：{', '.join(payload['apps']) or '-'}")
    removed = payload["removed_from_config"]
    if removed:
        action = "将从 XADMIN_APPS 移除" if payload["dry_run"] else "已从 XADMIN_APPS 移除"
        lines.append(f"{action}：{', '.join(removed)}")
    else:
        lines.append("XADMIN_APPS 中未找到该包的 app，配置无需修改")
    lines.append(f"配置文件：{config_path}")
    lines.append("数据保留：不删除任何数据表、记录或文件（retained_data=true）")
    package_id = payload["package_id"]
    lines.append(f"后续显式清理数据：python manage.py xadmin package purge {package_id} --dry-run")
    lines.append(
        f"        确认清理：python manage.py xadmin package purge {package_id} "
        f"--backup <备份目录> --confirm {package_id}"
    )
    return lines
