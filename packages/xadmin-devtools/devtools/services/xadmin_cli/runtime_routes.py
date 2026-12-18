#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin runtime routes`` 只读动作：输出进程内 runtime 路由表快照.

仅读取进程级 :class:`RuntimeRouteRegistry`（不访问数据库、不改状态、不加载插件）；
``--json`` 时载荷为 ``{"ok": true, "routes": [...]}``，每条含 pattern / methods /
package_id / name / requires_auth / public / permission / metadata。
"""

from __future__ import annotations

from typing import Any

from common.core.plugin.routes import describe_runtime_routes

from .output import CliResult, format_table

__all__ = ["run_runtime_routes"]


def _routes_table(routes: list[dict[str, Any]]) -> str:
    columns = ("PACKAGE", "METHODS", "PATTERN", "NAME", "鉴权", "公开", "权限点")
    rows = [
        (
            str(item.get("package_id") or "-"),
            ",".join(str(method) for method in item.get("methods") or []) or "*",
            str(item.get("pattern") or "-"),
            str(item.get("name") or "-"),
            "是" if item.get("requires_auth") else "否",
            "是" if item.get("public") else "否",
            str(item.get("permission") or "-"),
        )
        for item in routes
    ]
    return format_table(columns, rows)


def run_runtime_routes(options: dict[str, Any]) -> CliResult:
    """返回 runtime 路由表只读快照（文本表或 ``--json`` 单 JSON 载荷）。"""

    routes = describe_runtime_routes()
    result = CliResult(payload={"ok": True, "routes": routes}, exit_code=0)
    if options.get("json_output"):
        return result
    result.lines.append(f"[xadmin runtime routes] 共 {len(routes)} 条")
    if routes:
        result.lines.append(_routes_table(routes))
    else:
        result.lines.append("当前进程未登记任何 runtime 路由")
    return result
