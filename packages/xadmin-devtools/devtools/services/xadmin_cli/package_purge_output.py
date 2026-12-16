#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package purge / restore`` 输出层：JSON 载荷构造、失败结果与人类可读摘要。"""

from __future__ import annotations

from typing import Any

from common.core.package import PackageManifest, Problem

from .output import CliResult, format_table, problem_to_dict, problems_to_error_lines


def purge_payload(
    *,
    ok: bool,
    package_id: str,
    dry_run: bool,
    backup: str | None = None,
    models: list[str] | None = None,
    tables: list[str] | None = None,
    row_counts: dict[str, int] | None = None,
    deleted_rows: int = 0,
    audit_log_id: int | None = None,
    problems: list[Problem] | None = None,
) -> dict[str, Any]:
    """构造 ``xadmin package purge`` 协议 JSON 载荷（字段严格按接口协议顺序）。"""

    return {
        "ok": ok,
        "package_id": package_id,
        "dry_run": dry_run,
        "backup": backup,
        "models": list(models or []),
        "tables": list(tables or []),
        "row_counts": dict(row_counts or {}),
        "deleted_rows": deleted_rows,
        "audit_log_id": audit_log_id,
        "problems": [problem_to_dict(problem) for problem in (problems or [])],
    }


def purge_failure(
    *,
    package_id: str,
    dry_run: bool,
    problem: Problem,
    backup: str | None = None,
    models: list[str] | None = None,
    tables: list[str] | None = None,
    row_counts: dict[str, int] | None = None,
) -> CliResult:
    """构造 purge 失败结果（退出码 1 + stderr 诊断行）。"""

    payload = purge_payload(
        ok=False,
        package_id=package_id,
        dry_run=dry_run,
        backup=backup,
        models=models,
        tables=tables,
        row_counts=row_counts,
        problems=[problem],
    )
    return CliResult(payload=payload, error_lines=problems_to_error_lines([problem]), exit_code=1)


def purge_lines(payload: dict[str, Any]) -> list[str]:
    """渲染 purge 人类模式摘要：模式、模型/表/行数表、备份路径与保留提示。"""

    mode = "dry-run（只读统计，不写盘不删除）" if payload["dry_run"] else "执行"
    lines = [f"[xadmin package purge] {payload['package_id']}（{mode}）"]
    labels, tables, counts = payload["models"], payload["tables"], payload["row_counts"]
    if labels:
        rows = [
            (label, tables[index] if index < len(tables) else "-", str(counts.get(label, 0)))
            for index, label in enumerate(labels)
        ]
        lines.append(format_table(("模型", "数据表", "行数"), rows))
    else:
        lines.append("模型：（无已装配的 concrete 模型，计划为空）")
    if payload["dry_run"]:
        lines.append("数据保留：dry-run 未删除任何数据、未写入备份")
    else:
        lines.append(f"备份文件：{payload['backup']}")
        lines.append(f"删除行数：{payload['deleted_rows']}")
        audit_log_id = payload["audit_log_id"]
        lines.append(f"审计日志：{audit_log_id if audit_log_id is not None else '-'}")
        lines.append("备份保留：备份文件与 sidecar 已保留，可执行 xadmin package restore <backup_file> 恢复")
    return lines


def purge_success_result(
    *,
    manifest: PackageManifest,
    dry_run: bool,
    models: list[Any],
    tables: list[str],
    row_counts: dict[str, int],
    backup: str | None,
    deleted_rows: int,
    audit_log_id: int | None,
    options: dict[str, Any],
) -> CliResult:
    """构造 purge 成功结果；非 ``--json`` 时附带人类摘要行。"""

    payload = purge_payload(
        ok=True,
        package_id=manifest.id,
        dry_run=dry_run,
        backup=backup,
        models=[str(model._meta.label) for model in models],
        tables=tables,
        row_counts=row_counts,
        deleted_rows=deleted_rows,
        audit_log_id=audit_log_id,
    )
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(purge_lines(payload))
    return result


def restore_payload(
    *,
    ok: bool,
    backup: str,
    audit_log_id: int | None = None,
    problems: list[Problem] | None = None,
) -> dict[str, Any]:
    """构造 ``xadmin package restore`` 协议 JSON 载荷。"""

    return {
        "ok": ok,
        "backup": backup,
        "restored": ok,
        "audit_log_id": audit_log_id if ok else None,
        "problems": [problem_to_dict(problem) for problem in (problems or [])],
    }


def restore_failure(backup: str, problem: Problem) -> CliResult:
    """构造 restore 失败结果（退出码 1 + stderr 诊断行）。"""

    payload = restore_payload(ok=False, backup=backup, problems=[problem])
    return CliResult(payload=payload, error_lines=problems_to_error_lines([problem]), exit_code=1)


def restore_lines(payload: dict[str, Any]) -> list[str]:
    """渲染 restore 人类模式摘要：备份文件、状态与审计日志。"""

    return [
        f"[xadmin package restore] {payload['backup']}（已恢复）",
        f"备份文件：{payload['backup']}",
        f"审计日志：{payload['audit_log_id'] if payload['audit_log_id'] is not None else '-'}",
    ]
