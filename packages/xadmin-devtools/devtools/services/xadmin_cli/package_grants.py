#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package grant / revoke / grants``：托管包显式权限授权 CLI.

- ``grant``：为已托管包授予具体权限（拒绝通配 ``*``；``prefix.*`` 允许），写授权记录与事件；
- ``revoke``：撤销已授权限；
- ``grants``：只读列出该包当前全部显式授权；
- 未托管包统一返回 ``XADM-PKG-301``，权限名校验失败返回 ``XADM-PKG-103``。

授权 / 撤销只写 DB 控制面（推进权限代次）：运行中的服务由 watcher 轮询发现后代次并热重载
受影响的插件（不重复 ``on_activate``），CLI 进程不直接改动运行中的服务。
"""

from __future__ import annotations

from typing import Any

from common.core.package import Problem
from devtools.services.plugin_control_plane import (
    get_installation,
    grant_permissions,
    list_grants,
    record_lifecycle_event,
    revoke_permissions,
)

from .output import CliResult, format_problem, format_table, problem_to_dict
from .runtime import SERVER_APPLY_NEXT_POLL, SERVER_APPLY_NOTE


def _failure(action: str, package_id: str, problem: Problem) -> CliResult:
    record_lifecycle_event(package_id, action, payload={"ok": False, "error": problem.message})
    payload: dict[str, Any] = {
        "ok": False,
        "action": action,
        "package_id": package_id,
        "permissions": [],
        "granted": [],
        "problems": [problem_to_dict(problem)],
    }
    result = CliResult(payload=payload, error_lines=[format_problem(problem)], exit_code=1)
    result.lines.append(f"[xadmin package {action}] {package_id or '-'}：失败（{problem.code}）")
    return result


def _success_payload(
    action: str, package_id: str, permissions: list[str], grants: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "ok": True,
        "action": action,
        "package_id": package_id,
        "permissions": permissions,
        "granted": grants,
        "granted_permissions": [str(item.get("permission") or "") for item in grants],
        "problems": [],
    }


def _grants_table(grants: list[dict[str, Any]]) -> str:
    rows = [
        (
            str(item.get("package_id") or ""),
            str(item.get("permission") or ""),
            str(item.get("granted_by") or "-"),
            str(item.get("reason") or "-"),
        )
        for item in grants
    ]
    return format_table(("包", "权限", "授权人", "原因"), rows)


def _ensure_managed(action: str, package_id: str) -> CliResult | None:
    if not package_id:
        return _failure(action, package_id, Problem(code="XADM-PKG-103", message="package_id 不能为空"))
    if get_installation(package_id) is None:
        problem = Problem(code="XADM-PKG-301", message=f"未找到托管包安装记录：{package_id}", package=package_id)
        return _failure(action, package_id, problem)
    return None


def _mutation_problem(package_id: str, exc: Exception) -> Problem:
    if isinstance(exc, ValueError):
        return Problem(code="XADM-PKG-103", message=f"权限校验失败：{exc}", package=package_id)
    return Problem(code="XADM-PKG-424", message=f"授权记录写入失败：{exc}", package=package_id)


def _requested_permissions(options: dict[str, Any]) -> list[str]:
    raw = options.get("permissions") or []
    if isinstance(raw, str):
        raw = [raw]
    return [str(item) for item in raw]


def run_grant(options: dict[str, Any]) -> CliResult:
    package_id = str(options.get("package_id") or "").strip()
    permissions = _requested_permissions(options)
    blocked = _ensure_managed("grant", package_id)
    if blocked is not None:
        return blocked
    try:
        grants = grant_permissions(
            package_id,
            permissions,
            actor=options.get("actor") or "",
            reason=str(options.get("reason") or ""),
        )
    except Exception as exc:  # noqa: BLE001 权限校验 / 写入异常转结构化失败
        return _failure("grant", package_id, _mutation_problem(package_id, exc))
    payload = _success_payload("grant", package_id, permissions, grants)
    payload["server_apply"] = SERVER_APPLY_NEXT_POLL
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.append(f"[xadmin package grant] {package_id}：已授权 {len(grants)} 项")
        if grants:
            result.lines.append(_grants_table(grants))
        result.lines.append(SERVER_APPLY_NOTE)
    return result


def run_revoke(options: dict[str, Any]) -> CliResult:
    package_id = str(options.get("package_id") or "").strip()
    permissions = _requested_permissions(options)
    blocked = _ensure_managed("revoke", package_id)
    if blocked is not None:
        return blocked
    try:
        grants = revoke_permissions(package_id, permissions)
    except Exception as exc:  # noqa: BLE001 权限校验 / 写入异常转结构化失败
        return _failure("revoke", package_id, _mutation_problem(package_id, exc))
    payload = _success_payload("revoke", package_id, permissions, grants)
    payload["server_apply"] = SERVER_APPLY_NEXT_POLL
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.append(f"[xadmin package revoke] {package_id}：剩余授权 {len(grants)} 项")
        if grants:
            result.lines.append(_grants_table(grants))
        result.lines.append(SERVER_APPLY_NOTE)
    return result


def run_grants(options: dict[str, Any]) -> CliResult:
    package_id = str(options.get("package_id") or "").strip()
    blocked = _ensure_managed("grants", package_id)
    if blocked is not None:
        return blocked
    grants = list_grants(package_id)
    permissions = [str(item.get("permission") or "") for item in grants]
    payload = _success_payload("grants", package_id, permissions, grants)
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.append(f"[xadmin package grants] {package_id}：显式授权 {len(grants)} 项")
        if grants:
            result.lines.append(_grants_table(grants))
    return result
