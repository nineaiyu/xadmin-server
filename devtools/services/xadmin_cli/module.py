#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一 CLI 模块读取面：``xadmin module list / show``（只读，不写配置）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from common.core.modules import (
    CORE,
    DEFAULT_PRESET,
    OPTIONAL,
    STANDARD,
    all_module_specs,
    deployment_config,
    module_index,
    preview_modules,
    resolve_modules,
)
from common.core.modules import catalog as module_catalog
from common.core.package import Problem

from .output import CliResult, format_problem, format_table, problem_to_dict

_LEVEL_LABELS = {CORE: "内核", STANDARD: "标配", OPTIONAL: "可选"}
_LEVEL_ORDER = {CORE: 0, STANDARD: 1, OPTIONAL: 2}


def _builtin_ids() -> set[str]:
    return {spec.id for spec in module_catalog.MODULES}


def module_to_dto(spec: Any, *, enabled: bool, builtin_ids: set[str] | None = None) -> dict[str, Any]:
    """ModuleSpec → 协议 ModuleDTO（字段见数据结构文档 §9.2）。"""

    builtins = _builtin_ids() if builtin_ids is None else builtin_ids
    return {
        "id": spec.id,
        "name": spec.label,
        "level": spec.level,
        "depends": list(spec.depends),
        "owner": spec.owner,
        "menus": list(spec.menus),
        "routes": list(spec.routes),
        "ws": list(spec.ws_routes),
        "tasks": [],
        "permissions": list(spec.permissions),
        "enabled": bool(enabled),
        "source": "builtin" if spec.id in builtins else "app",
    }


def _sorted_specs(specs: Any) -> list[Any]:
    return sorted(specs, key=lambda spec: (_LEVEL_ORDER.get(spec.level, 9), spec.id))


def _resolve_for_list(options: dict[str, Any]) -> tuple[Any, bool]:
    preview = any(
        (
            options.get("preset"),
            options.get("enable") is not None,
            options.get("disable") is not None,
        )
    )
    if preview:
        return (
            preview_modules(
                preset=options.get("preset"),
                enable=options.get("enable"),
                disable=options.get("disable"),
            ),
            True,
        )
    return resolve_modules(), False


def _current_preset(options: dict[str, Any]) -> str:
    given = options.get("preset")
    if given:
        return str(given)
    try:
        return str(deployment_config()[0])
    except ImproperlyConfigured:
        return str(DEFAULT_PRESET)


def _module_problem(message: str, module: str = "") -> Problem:
    return Problem(code="XADM-MOD-001", message=message, module=module)


def _list_lines(resolution: Any, modules: list[dict[str, Any]], *, preview: bool) -> list[str]:
    title = "预演，未改动实际配置" if preview else "当前生效"
    lines = [f"[xadmin module list] preset={resolution.preset}（{title}）"]
    columns = ("ID", "名称", "等级", "启用", "归属", "依赖", "菜单", "路由", "来源")
    rows = [
        (
            str(item["id"]),
            str(item["name"]),
            _LEVEL_LABELS.get(str(item["level"]), str(item["level"])),
            "启用" if item["enabled"] else "停用",
            str(item["owner"] or "-"),
            ",".join(str(dep) for dep in item["depends"]) or "-",
            ",".join(str(menu) for menu in item["menus"]) or "-",
            ",".join(str(route) for route in item["routes"]) or "-",
            str(item["source"]),
        )
        for item in modules
    ]
    lines.append(format_table(columns, rows))
    enabled_count = sum(1 for item in modules if item["enabled"])
    lines.append("")
    lines.append(f"已启用 {enabled_count} / {len(modules)} 个模块")
    disabled = [str(item["id"]) for item in modules if not item["enabled"]]
    if disabled:
        lines.append(f"停用：{', '.join(disabled)}")
    return lines


def run_list(options: dict[str, Any]) -> CliResult:
    """列出全部模块与当前/预演启用状态。"""

    try:
        resolution, preview = _resolve_for_list(options)
    except ImproperlyConfigured as exc:
        preset = _current_preset(options)
        problem = _module_problem(str(exc))
        payload = {
            "ok": False,
            "preset": preset,
            "count": 0,
            "modules": [],
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result

    builtins = _builtin_ids()
    specs = _sorted_specs(all_module_specs())
    modules = [module_to_dto(spec, enabled=spec.id in resolution.enabled, builtin_ids=builtins) for spec in specs]
    payload = {
        "ok": True,
        "preset": resolution.preset,
        "count": len(modules),
        "modules": modules,
        "problems": [],
    }
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_list_lines(resolution, modules, preview=preview))
    return result


def _show_lines(dto: dict[str, Any]) -> list[str]:
    return [
        f"[xadmin module show] {dto['id']}",
        f"名称：{dto['name']}",
        f"等级：{dto['level']}",
        f"状态：{'启用' if dto['enabled'] else '停用'}",
        f"来源：{dto['source']}",
        f"归属：{dto['owner'] or '-'}",
        f"依赖：{','.join(str(dep) for dep in dto['depends']) or '-'}",
        f"菜单：{','.join(str(menu) for menu in dto['menus']) or '-'}",
        f"路由：{','.join(str(route) for route in dto['routes']) or '-'}",
        f"WS：{','.join(str(item) for item in dto['ws']) or '-'}",
        f"任务：{','.join(str(item) for item in dto['tasks']) or '-'}",
        f"权限：{','.join(str(item) for item in dto['permissions']) or '-'}",
    ]


def _show_failure(message: str, module_id: str = "", *, tag_module: bool = False) -> CliResult:
    problem = _module_problem(message, module=module_id if tag_module else "")
    payload = {"ok": False, "module": None, "problems": [problem_to_dict(problem)]}
    result = CliResult(payload=payload, exit_code=1)
    result.error_lines.append(format_problem(problem))
    return result


def _find_spec(module_id: str) -> Any:
    spec = module_index().get(module_id)
    if spec is not None:
        return spec
    return next((item for item in all_module_specs() if item.id == module_id), None)


def run_show(options: dict[str, Any]) -> CliResult:
    """展示单个模块声明与启用状态；未知 id 返回 XADM-MOD-001。"""

    module_id = str(options.get("module_id") or "")
    try:
        spec = _find_spec(module_id)
    except ImproperlyConfigured as exc:
        return _show_failure(str(exc))
    if spec is None:
        return _show_failure(f"未找到模块：{module_id}", module_id, tag_module=True)
    try:
        resolution = resolve_modules()
    except ImproperlyConfigured as exc:
        return _show_failure(str(exc))
    dto = module_to_dto(spec, enabled=spec.id in resolution.enabled)
    payload = {"ok": True, "module": dto, "problems": []}
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_show_lines(dto))
    return result


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "show": run_show,
}


def run_module_command(action: str, options: dict[str, Any]) -> CliResult:
    """按 action 分发 module 子命令并返回统一结果对象。"""

    handler = _HANDLERS.get(action)
    if handler is None:
        problem = _module_problem(f"未知子命令：{action}")
        return CliResult(
            payload={"ok": False, "problems": [problem_to_dict(problem)]},
            error_lines=[format_problem(problem)],
            exit_code=2,
        )
    return handler(options)
