#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一 CLI 模块入口：``xadmin module list / show / enable / disable / clear-override``。"""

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
    load_override,
    module_index,
    official_module_specs,
    override_active,
    preset_module_ids,
    preview_modules,
    resolve_modules,
    save_override,
)
from common.core.package import Problem

from .output import CliResult, format_problem, format_table, problem_to_dict

_LEVEL_LABELS = {CORE: "内核", STANDARD: "标配", OPTIONAL: "可选"}
_LEVEL_ORDER = {CORE: 0, STANDARD: 1, OPTIONAL: 2}
_PLUGIN_RUNTIME_HINT = (
    "注意：停用 plugin_runtime 会停用运行时插件宿主（运行时插件控制面端点、公开扩展资产与扩展路由不加载；"
    "已安装/已启用的运行时插件不会加载）。"
)
_OVERRIDE_WARNING = (
    "注意：存在后台覆盖行（系统管理 → 模块管理 写入，存于 system.ModuleOverride 表），"
    "其优先级高于 config.yml / 环境变量——当前修改部署基线不会生效。\n"
    "恢复部署基线：python manage.py xadmin module clear-override 后重启进程。"
)


def _builtin_ids() -> set[str]:
    """官方清单（``xadmin.json``）声明的模块 id 集合；其余发现来源一律归第三方 app。"""

    return {spec.id for spec in official_module_specs()}


def _module_tasks(module_id: str) -> list[str]:
    """模块名下登记的周期任务路径（``@register_as_period_task(module=...)`` 装饰器声明）。"""

    from common.celery.decorator import get_register_period_tasks

    try:
        from task.contracts import ensure_tasks_registered

        ensure_tasks_registered()
    except Exception:  # noqa: BLE001 测试 / 最小配置下无法补扫任务模块时退回已注册项
        pass
    tasks: list[str] = []
    for entry in get_register_period_tasks():
        for _name, detail in entry.items():
            if not isinstance(detail, dict) or detail.get("module") != module_id:
                continue
            task = detail.get("task")
            if task and str(task) not in tasks:
                tasks.append(str(task))
    return sorted(tasks)


def module_to_dto(
    spec: Any,
    *,
    enabled: bool,
    builtin_ids: set[str] | None = None,
    package_disabled: bool = False,
) -> dict[str, Any]:
    """ModuleSpec → 协议 ModuleDTO（字段见数据结构文档 §9.2）。"""

    builtins = _builtin_ids() if builtin_ids is None else builtin_ids
    return {
        "id": spec.id,
        "name": spec.label,
        "labelKey": spec.resolved_label_key,
        "level": spec.level,
        "depends": list(spec.depends),
        "owner": spec.owner,
        "menus": list(spec.menus),
        "routes": list(spec.routes),
        "ws": list(spec.ws_routes),
        "tasks": _module_tasks(spec.id),
        "permissions": list(spec.permissions),
        "enabled": bool(enabled),
        # 所属官方包被 PACKAGE_DISABLE 摘除：恒停用，不可经 MODULE_ENABLE / 后台覆盖加白
        "package_disabled": bool(package_disabled),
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
    if "plugin_runtime" in disabled:
        lines.append(_PLUGIN_RUNTIME_HINT)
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
    modules = [
        module_to_dto(
            spec,
            enabled=spec.id in resolution.enabled,
            builtin_ids=builtins,
            package_disabled=spec.id in resolution.package_disabled,
        )
        for spec in specs
    ]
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
    dto = module_to_dto(
        spec,
        enabled=spec.id in resolution.enabled,
        package_disabled=spec.id in resolution.package_disabled,
    )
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


def _toggle_failure(message: str, module_id: str = "") -> CliResult:
    problem = _module_problem(message, module=module_id)
    payload = {
        "ok": False,
        "changes": [],
        "preset": None,
        "enable": [],
        "disable": [],
        "problems": [problem_to_dict(problem)],
    }
    result = CliResult(payload=payload, exit_code=1)
    result.error_lines.append(format_problem(problem))
    return result


def _toggle_modules(options: dict[str, Any], *, enable: bool) -> CliResult:
    """写入后台覆盖行启用/停用模块（等价模块管理页，重启后生效）。"""

    target_ids = list(dict.fromkeys(str(item) for item in (options.get("module_ids") or []) if str(item)))
    if not target_ids:
        return _toggle_failure("缺少模块 id")
    try:
        index = module_index()
    except ImproperlyConfigured as exc:
        return _toggle_failure(str(exc))
    unknown = [module_id for module_id in target_ids if module_id not in index]
    if unknown:
        return _toggle_failure(f"未知模块：{', '.join(unknown)}；可用模块：{', '.join(sorted(index))}")
    if not enable:
        core_ids = [module_id for module_id in target_ids if index[module_id].level == CORE]
        if core_ids:
            return _toggle_failure(f"内核模块不可关闭：{', '.join(core_ids)}")

    try:
        override = load_override()
        if override is not None:
            preset, base_enable, base_disable = override.preset, list(override.enable), list(override.disable)
        else:
            preset, base_enable, base_disable = deployment_config()
            base_enable, base_disable = list(base_enable), list(base_disable)
        current = preview_modules(preset=preset, enable=base_enable, disable=base_disable)
        desired = set(current.enabled)
        changes: list[dict[str, Any]] = []
        for module_id in target_ids:
            if (module_id in desired) == enable:
                continue
            if enable:
                desired.add(module_id)
            else:
                desired.discard(module_id)
            changes.append({"id": module_id, "enabled": enable})
        defaults = preset_module_ids(preset)
        new_enable = sorted(desired - defaults)
        new_disable = sorted(defaults - desired)
        preview_modules(preset=preset, enable=new_enable, disable=new_disable)
        if changes:
            save_override(preset=preset, enable=new_enable, disable=new_disable)
    except ImproperlyConfigured as exc:
        return _toggle_failure(str(exc))
    except Exception as exc:  # noqa: BLE001 数据库不可用时转成可读问题返回
        return _toggle_failure(f"写入后台覆盖行失败：{exc}")

    payload: dict[str, Any] = {
        "ok": True,
        "changes": changes,
        "preset": preset,
        "enable": new_enable,
        "disable": new_disable,
        "problems": [],
    }
    disabling_runtime = not enable and any(item["id"] == "plugin_runtime" for item in changes)
    if disabling_runtime:
        payload["notice"] = _PLUGIN_RUNTIME_HINT
    result = CliResult(payload=payload)
    if options.get("json_output"):
        return result
    if changes:
        verb = "启用" if enable else "停用"
        ids_text = ", ".join(item["id"] for item in changes)
        result.lines.append(
            f"已写入后台覆盖行（等价后台「模块管理」保存）：{verb} {ids_text}（preset={preset}）。重启进程后生效。"
        )
        if disabling_runtime:
            result.lines.append(_PLUGIN_RUNTIME_HINT)
    else:
        result.lines.append("无变化：目标模块已处于请求状态（未写入覆盖行）。")
    return result


def run_enable(options: dict[str, Any]) -> CliResult:
    """启用模块（写入后台覆盖行，重启后生效）。"""

    return _toggle_modules(options, enable=True)


def run_disable(options: dict[str, Any]) -> CliResult:
    """停用模块（写入后台覆盖行，重启后生效；内核模块不可停用）。"""

    return _toggle_modules(options, enable=False)


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "show": run_show,
    "enable": run_enable,
    "disable": run_disable,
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
