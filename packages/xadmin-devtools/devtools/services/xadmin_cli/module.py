#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一 CLI 模块读取面：``xadmin module list / show / clear-override``（只读 + 恢复通道）。"""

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
    clear_override,
    config_snippet,
    deployment_config,
    module_index,
    official_module_specs,
    override_active,
    preview_modules,
    resolve_modules,
)
from common.core.package import Problem

from .output import CliResult, format_problem, format_table, problem_to_dict

_LEVEL_LABELS = {CORE: "内核", STANDARD: "标配", OPTIONAL: "可选"}
_LEVEL_ORDER = {CORE: 0, STANDARD: 1, OPTIONAL: 2}
_OVERRIDE_WARNING = (
    "注意：存在后台覆盖行（系统管理 → 模块管理 写入，存于 system.ModuleOverride 表），"
    "其优先级高于 config.yml / 环境变量——当前修改部署基线不会生效。\n"
    "恢复部署基线：python manage.py xadmin module clear-override 后重启进程。"
)


def _builtin_ids() -> set[str]:
    """官方清单（``xadmin.json``）声明的模块 id 集合；其余发现来源一律归第三方 app。"""

    return {spec.id for spec in official_module_specs()}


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


def _config_lines(resolution: Any) -> list[str]:
    return [
        "# 粘贴到 xadmin-server/config.yml 后重启进程生效",
        config_snippet(resolution),
        "# 模块清单与裁剪语义：docs/architecture/模块化与功能裁剪.md",
    ]


def _impact_lines(resolution: Any) -> tuple[dict[str, Any] | None, list[str], Problem | None]:
    """影响面（只读）；数据库不可用时返回 ``Problem``。"""

    if not resolution.disabled:
        return {"disabled": []}, ["影响面：全量启用，无菜单/权限点被隐藏。"], None
    from django.db import OperationalError, ProgrammingError

    from system.contracts import module_impact

    try:
        impact = module_impact(resolution)
    except ProgrammingError as exc:
        return None, [], _module_problem(f"菜单表不可用（是否已执行 migrate？）：{exc}")
    except OperationalError as exc:
        return None, [], _module_problem(f"无法读取数据库（检查 DB 配置与连通性）：{exc}")

    total, hidden = impact["total"], impact["hidden"]
    lines = [
        f"影响面（当前库实时数据，只读）：菜单行 "
        f"{total['directories'] + total['pages'] + total['permissions']}"
        f"（目录 {total['directories']} / 页面 {total['pages']} / 权限点 {total['permissions']}）",
        f"  将隐藏：目录 {hidden['directories']} / 页面 {hidden['pages']} / 权限点 {hidden['permissions']}"
        f"    仍可见：页面 {total['pages'] - hidden['pages']} / 权限点 {total['permissions'] - hidden['permissions']}",
        "",
        "  模块                      等级      目录  页面  权限点  路由",
    ]
    for item in impact["modules"]:
        lines.append(
            f"  {item['id']:<24}{_LEVEL_LABELS.get(item['level'], item['level']):<8}"
            f"{item['directories']:>5}{item['pages']:>6}{item['permissions']:>8}{item['routes']:>6}"
        )
    lines.append("")
    lines.append("  受影响角色（绑定菜单 / 其中被隐藏 / 在册用户；授权数据无需改动，运行期过滤）")
    for role in impact["roles"]:
        if role["hidden"]:
            lines.append(f"    {role['name']:<24}{role['bound']:>5} /{role['hidden']:>5} /{role['users']:>5}")
    if impact["tables"]:
        table_total = sum(item["rows"] for item in impact["tables"])
        lines.append("")
        lines.append(
            f"  相关业务数据保留：命中可选模块的 {len(impact['tables'])} 张表共约 {table_total} 行（裁剪不删除任何行）"
        )
    return impact, lines, None


def _append_override_warning(result: CliResult) -> None:
    if override_active():
        result.error_lines.append(_OVERRIDE_WARNING)


def run_list(options: dict[str, Any]) -> CliResult:
    """列出全部模块与当前/预演启用状态；支持 --config 片段与 --impact 影响面。"""

    try:
        resolution, preview = _resolve_for_list(options)
    except ImproperlyConfigured as exc:
        preset = _current_preset(options)
        problem = _module_problem(str(exc))
        failure_payload = {
            "ok": False,
            "preset": preset,
            "count": 0,
            "modules": [],
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=failure_payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result

    builtins = _builtin_ids()
    specs = _sorted_specs(all_module_specs())
    modules = [module_to_dto(spec, enabled=spec.id in resolution.enabled, builtin_ids=builtins) for spec in specs]
    payload: dict[str, Any] = {
        "ok": True,
        "preset": resolution.preset,
        "count": len(modules),
        "modules": modules,
        "problems": [],
    }
    want_config = bool(options.get("config"))
    want_impact = bool(options.get("impact"))
    if want_config:
        payload["config"] = config_snippet(resolution)
    impact_lines: list[str] = []
    if want_impact:
        impact, impact_lines, impact_problem = _impact_lines(resolution)
        if impact_problem is not None:
            payload["ok"] = False
            payload["problems"] = [problem_to_dict(impact_problem)]
            result = CliResult(payload=payload, exit_code=1)
            result.error_lines.append(format_problem(impact_problem))
            return result
        payload["impact"] = impact
    result = CliResult(payload=payload)
    _append_override_warning(result)
    if not options.get("json_output"):
        if want_config:
            result.lines.extend(_config_lines(resolution))
        else:
            result.lines.extend(_list_lines(resolution, modules, preview=preview))
        if want_impact:
            result.lines.append("")
            result.lines.extend(impact_lines)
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
    _append_override_warning(result)
    if not options.get("json_output"):
        result.lines.extend(_show_lines(dto))
    return result


def run_clear_override(options: dict[str, Any]) -> CliResult:
    """删除后台覆盖行，模块组合恢复部署基线（覆盖引用已移除模块导致解析失败时的恢复通道）。"""

    try:
        removed = clear_override()
    except Exception as exc:  # noqa: BLE001 数据库不可用时转成可读问题返回
        problem = _module_problem(f"清除后台覆盖行失败：{exc}")
        payload = {"ok": False, "removed": 0, "problems": [problem_to_dict(problem)]}
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result
    payload = {"ok": True, "removed": removed, "problems": []}
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.append(
            f"已清除后台覆盖行 {removed} 行；模块组合恢复为部署基线（config.yml / 环境变量），重启进程后生效。"
        )
    return result


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "show": run_show,
    "clear-override": run_clear_override,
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
