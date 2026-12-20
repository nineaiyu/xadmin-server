#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package inprocess-opt-in / inprocess-opt-out / inprocess-opt-ins`` CLI.

管理员逐包显式授权第三方插件在宿主进程内执行（inprocess）。签名可信不等于执行可信：
第三方默认只能 subprocess + 隔离；只有这里写入的 DB 授权事件（同时是审计记录）才放行
inprocess，且加载时会告警。撤销写一条撤销事件（最新一条事件生效）。

授权 / 撤销只写 DB 控制面（推进权限代次）：运行中的服务由 watcher 轮询发现后收敛
（撤销后重载被执行门禁拒绝即停用插件，fail-closed），CLI 进程不直接改动运行中的服务。
"""

from __future__ import annotations

from typing import Any

from common.core.package import Problem
from devtools.services.plugin_control_plane import get_installation
from devtools.services.plugin_inprocess_opt_in import (
    grant_inprocess_opt_in,
    inprocess_opt_in_events,
    inprocess_opt_in_ids,
    revoke_inprocess_opt_in,
)

from .output import CliResult, format_problem, format_table, problem_to_dict
from .runtime import SERVER_APPLY_NEXT_POLL, SERVER_APPLY_NOTE


def _failure(action: str, package_id: str, problem: Problem) -> CliResult:
    payload: dict[str, Any] = {
        "ok": False,
        "action": action,
        "package_id": package_id,
        "inprocess_opt_in": [],
        "problems": [problem_to_dict(problem)],
    }
    result = CliResult(payload=payload, error_lines=[format_problem(problem)], exit_code=1)
    result.lines.append(f"[xadmin package {action}] {package_id or '-'}：失败（{problem.code}）")
    return result


def _ensure_managed(action: str, package_id: str) -> CliResult | None:
    if not package_id:
        return _failure(action, package_id, Problem(code="XADM-PKG-103", message="package_id 不能为空"))
    if get_installation(package_id) is None:
        problem = Problem(code="XADM-PKG-301", message=f"未找到托管包安装记录：{package_id}", package=package_id)
        return _failure(action, package_id, problem)
    return None


def _events_table(events: list[dict[str, Any]]) -> str:
    rows = [
        (
            str(item.get("created_at") or "-"),
            str(item.get("package_id") or ""),
            str(item.get("action") or ""),
            str(item.get("actor") or "-"),
            str(item.get("reason") or "-"),
        )
        for item in events
    ]
    return format_table(("时间", "包", "动作", "操作者", "原因"), rows)


def _run_mutation(action: str, options: dict[str, Any], *, grant: bool) -> CliResult:
    package_id = str(options.get("package_id") or "").strip()
    blocked = _ensure_managed(action, package_id)
    if blocked is not None:
        return blocked
    try:
        if grant:
            grant_inprocess_opt_in(
                package_id,
                actor=str(options.get("actor") or ""),
                reason=str(options.get("reason") or ""),
            )
        else:
            revoke_inprocess_opt_in(
                package_id,
                actor=str(options.get("actor") or ""),
                reason=str(options.get("reason") or ""),
            )
    except Exception as exc:  # noqa: BLE001 写入异常转结构化失败
        problem = Problem(code="XADM-PKG-424", message=f"inprocess 授权事件写入失败：{exc}", package=package_id)
        return _failure(action, package_id, problem)
    ids = sorted(inprocess_opt_in_ids())
    payload: dict[str, Any] = {
        "ok": True,
        "action": action,
        "package_id": package_id,
        "inprocess_opt_in": ids,
        "opted_in": package_id in ids,
        "server_apply": SERVER_APPLY_NEXT_POLL,
        "problems": [],
    }
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        state = "已授权（加载时会告警）" if package_id in ids else "未授权"
        result.lines.append(f"[xadmin package {action}] {package_id}：{state}")
        if grant:
            result.lines.append("注意：inprocess 无进程隔离、线程不可强杀；能 subprocess 就不要 opt-in。")
        else:
            result.lines.append("撤销后运行中的插件会在收敛时被停用（fail-closed）。")
        result.lines.append(SERVER_APPLY_NOTE)
    return result


def run_inprocess_opt_in(options: dict[str, Any]) -> CliResult:
    """授权第三方包在宿主进程内执行（写授权事件 + 审计）."""

    return _run_mutation("inprocess-opt-in", options, grant=True)


def run_inprocess_opt_out(options: dict[str, Any]) -> CliResult:
    """撤销第三方包的 inprocess 授权（写撤销事件 + 审计）."""

    return _run_mutation("inprocess-opt-out", options, grant=False)


def run_inprocess_opt_ins(options: dict[str, Any]) -> CliResult:
    """只读列出 inprocess 管理员授权状态与审计事件."""

    package_id = str(options.get("package_id") or "").strip()
    events = inprocess_opt_in_events(package_id)
    ids = sorted(inprocess_opt_in_ids())
    if package_id:
        ids = [item for item in ids if item == package_id]
    payload: dict[str, Any] = {
        "ok": True,
        "action": "inprocess-opt-ins",
        "package_id": package_id,
        "inprocess_opt_in": ids,
        "events": events,
        "problems": [],
    }
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.append(f"[xadmin package inprocess-opt-ins] 当前授权 {len(ids)} 个")
        if events:
            result.lines.append(_events_table(events))
    return result
