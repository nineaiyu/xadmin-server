#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包 CLI 动作实现：list / show / validate（只读，不访问数据库）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from django.conf import settings

from common.core.package import (
    MANIFEST_FILENAME,
    PACKAGE_ENTRY_POINT_GROUP,
    PackageManifestError,
    Problem,
    SettingsSchemaError,
    diagnose_setting_key_mappings,
    discover_package_records,
    list_package_settings_schemas,
    load_package_manifest,
    package_dict,
    package_settings_schema_summary,
    validate_package_manifest,
    validate_package_registry,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from ..package_deep_check import check_package_deep, find_package_matches
from .output import CliResult, format_problem, format_table, problem_to_dict, problems_to_error_lines
from .package_create import run_create
from .package_display import package_table, settings_table, show_lines
from .package_grants import run_grant, run_grants, run_revoke

_DEEP_REGISTRY_NOTICE = "注册表模式不支持深度校验；请用 `xadmin package validate <路径> --deep`"


def _resolve_host(options: dict[str, Any]) -> str:
    host = options.get("host")
    if host:
        return str(host)
    return str(getattr(settings, "VERSION", "") or "").strip()


def _not_found_problem(target: str, label: str = "package") -> Problem:
    return Problem(code="XADM-PKG-301", message=f"未找到 {label}：{target}", package=target)


def _discovery_problems(records: Any) -> list[Problem]:
    return list(getattr(records, "problems", []))


def _has_errors(problems: list[Problem]) -> bool:
    return any(problem.severity != "warning" for problem in problems)


def _entry_point_manifest_paths() -> set[str]:
    """入口点（``xadmin.packages``）提供的清单真实路径集合（供 ``list --source entry-point`` 过滤）。"""

    from importlib.metadata import entry_points

    paths: set[str] = set()
    for entry_point in entry_points(group=PACKAGE_ENTRY_POINT_GROUP):
        try:
            provider = entry_point.load()
            value = provider() if callable(provider) else provider
        except Exception:  # noqa: BLE001 坏入口点由注册表发现报告，这里只跳过过滤
            continue
        if not isinstance(value, (str, Path)):
            continue
        candidate = Path(value)
        if candidate.is_file():
            paths.add(str(candidate.resolve()))
    return paths


def _selected_records(records: Any, options: dict[str, Any]) -> list[Any]:
    kind = options.get("kind")
    source = options.get("source")
    entry_points: set[str] = _entry_point_manifest_paths() if source == "entry-point" else set()
    selected = []
    for record in records:
        if kind and record.manifest.kind != kind:
            continue
        if source == "entry-point":
            manifest_path = str(Path(record.manifest_path).resolve()) if record.manifest_path else ""
            if manifest_path not in entry_points:
                continue
        elif source and record.source != source:
            continue
        selected.append(record)
    return selected


def run_list(options: dict[str, Any]) -> CliResult:
    records = discover_package_records()
    problems = [*_discovery_problems(records), *validate_package_registry(records, host_version=_resolve_host(options))]
    ok = not _has_errors(problems)
    selected = _selected_records(records, options)
    packages = [package_dict(record) for record in selected]
    payload = {
        "ok": ok,
        "count": len(packages),
        "packages": packages,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if ok else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if options.get("json_output"):
        return result
    if packages:
        result.lines.append(f"[xadmin package list] 发现 {len(packages)} 个包")
        result.lines.append(package_table(packages))
    else:
        result.lines.append("未发现包（请检查已安装 app 的 xadmin.json 清单或 xadmin.packages entry point）")
    return result


def _settings_schema_summary(record: Any) -> dict[str, Any] | None:
    manifest = record.manifest
    if not manifest.backend.settings_schema:
        return None
    try:
        summary: dict[str, Any] = package_settings_schema_summary(manifest)
        return summary
    except SettingsSchemaError as exc:
        return {
            "path": manifest.backend.settings_schema,
            "error": {"code": exc.code, "message": str(exc)},
        }


def run_show(options: dict[str, Any]) -> CliResult:
    package_id = str(options.get("package_id") or "")
    record = next((item for item in discover_package_records() if item.manifest.id == package_id), None)
    if record is None:
        problem = _not_found_problem(package_id)
        missing_payload: dict[str, Any] = {
            "ok": False,
            "package": None,
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=missing_payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result
    dto = package_dict(record)
    schema_summary = _settings_schema_summary(record)
    payload: dict[str, Any] = {
        "ok": True,
        "package": dto,
        "modules": dto["modules"],
        "settings_schema": schema_summary,
        "problems": [],
    }
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(show_lines(dto, schema_summary))
    return result


def _validate_single_path(
    raw_path: str, host: str, *, deep: bool = False, strict: bool = False
) -> tuple[list[Problem], int]:
    try:
        manifest = load_package_manifest(raw_path)
    except PackageManifestError as exc:
        return [Problem(code=exc.code, message=str(exc), path=raw_path)], 1
    manifest_file = str(Path(manifest.root) / MANIFEST_FILENAME)
    problems = validate_package_manifest(manifest, host_version=host, sdk_backend_version=PLUGIN_SDK_VERSION)
    mapped = [
        Problem(
            code=problem.code,
            message=problem.message,
            package=problem.package,
            module=problem.module,
            path=problem.path or manifest_file,
        )
        for problem in problems
    ]
    if deep:
        mapped.extend(check_package_deep(manifest, strict=strict))
    return mapped, 1


def run_validate(options: dict[str, Any]) -> CliResult:
    host = _resolve_host(options)
    raw_path = options.get("path")
    # 深度校验默认严格（含函数/类内延迟导入）；--strict 单独使用时同样隐含 --deep
    deep = bool(options.get("deep") or options.get("strict"))
    strict = bool(options.get("strict") or deep)
    registry_mode = not raw_path
    if raw_path:
        problems, checked = _validate_single_path(str(raw_path), host, deep=deep, strict=strict)
        target_label = str(raw_path)
    else:
        records = discover_package_records()
        problems = [*_discovery_problems(records), *validate_package_registry(records, host_version=host)]
        checked = len(records)
        target_label = "注册表"
        deep = False
    ok = not _has_errors(problems)
    payload: dict[str, Any] = {
        "ok": ok,
        "checked": checked,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    if deep:
        payload["deep"] = True
    elif registry_mode:
        payload["deep"] = False
        payload["notice"] = _DEEP_REGISTRY_NOTICE
    result = CliResult(payload=payload, exit_code=0 if ok else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output"):
        status = "通过" if ok else "失败"
        note = "，深度校验" if deep else ""
        if registry_mode:
            note = f"；{_DEEP_REGISTRY_NOTICE}"
        result.lines.append(
            f"[xadmin package validate] {target_label}：校验 {checked} 个，问题 {len(problems)} 个（{status}{note}）"
        )
    return result


def run_check(options: dict[str, Any]) -> CliResult:
    host = _resolve_host(options)
    records = discover_package_records()
    problems = [*_discovery_problems(records), *validate_package_registry(records, host_version=host)]
    ok = not _has_errors(problems)
    registered = sum(1 for record in records if record.registered is True)
    payload = {
        "ok": ok,
        "host": host,
        "checked": len(records),
        "registered": registered,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if ok else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output"):
        status = "通过" if ok else "失败"
        result.lines.append(
            f"[xadmin package check] 宿主 {host or '-'}：检查 {len(records)} 个包（已注册 {registered}），"
            f"问题 {len(problems)} 个（{status}）"
        )
    return result


def run_why(options: dict[str, Any]) -> CliResult:
    query = str(options.get("name") or "").strip()
    matches = find_package_matches(discover_package_records(), query)
    if not matches:
        problem = Problem(code="XADM-PKG-301", message=f"未找到匹配：{query}", package=query)
        payload: dict[str, Any] = {
            "ok": False,
            "query": query,
            "count": 0,
            "matches": [],
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        if not options.get("json_output"):
            result.lines.append(f"[xadmin package why] 未找到匹配：{query}")
        return result
    payload = {"ok": True, "query": query, "count": len(matches), "matches": matches}
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.append(f"[xadmin package why] {query}：命中 {len(matches)} 项")
        for item in matches:
            result.lines.append(
                f"  {item['package']}@{item['version']} [{item['kind']}] {item['id']}：{item['detail']}"
            )
    return result


def _diagnostic_problems(diagnostics: dict[str, Any]) -> list[Problem]:
    return [
        Problem(
            code=str(item.get("code") or "XADM-PKG-102"),
            message=str(item.get("message") or ""),
            package=str(item.get("package") or ""),
        )
        for item in diagnostics.get("conflicts") or []
    ]


def _single_settings_result(record: Any, schema: dict[str, Any] | None, diagnostics: dict[str, Any]) -> CliResult:
    manifest = record.manifest
    problems = _diagnostic_problems(diagnostics)
    if isinstance(schema, dict) and isinstance(schema.get("error"), dict):
        error = schema["error"]
        problems.append(Problem(code=str(error["code"]), message=str(error["message"]), package=manifest.id))
    payload: dict[str, Any] = {
        "ok": not problems,
        "package_id": manifest.id,
        "package": {
            "id": manifest.id,
            "name": manifest.name,
            "kind": manifest.kind,
            "registered": record.registered,
        },
        "settings_schema": schema,
        "diagnostics": diagnostics,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    return result


def _settings_human_lines(package_id: str, schema: Any, diagnostics: dict[str, Any]) -> list[str]:
    lines = [f"[xadmin package settings] {package_id}"]
    if not isinstance(schema, dict):
        lines.append("配置Schema：（未声明）")
    elif "error" in schema:
        lines.append(f"配置Schema：{schema.get('path') or '-'}（校验失败：{schema['error']['code']}）")
    else:
        lines.append(f"配置Schema：{schema.get('path') or '-'}（{schema.get('count', 0)} 项）")
        entries = schema.get("entries") or []
        if entries:
            lines.append(settings_table(entries))
    conflicts = diagnostics.get("conflicts") or []
    if conflicts:
        lines.append(f"键映射冲突：{len(conflicts)} 项")
        lines.extend(f"  [{item.get('code')}] {item.get('message')}" for item in conflicts)
    return lines


def run_settings(options: dict[str, Any]) -> CliResult:
    records = discover_package_records()
    package_id = str(options.get("package_id") or "")
    if package_id:
        record = next((item for item in records if item.manifest.id == package_id), None)
        if record is None:
            problem = _not_found_problem(package_id)
            missing_payload: dict[str, Any] = {
                "ok": False,
                "package_id": package_id,
                "package": None,
                "settings_schema": None,
                "diagnostics": None,
                "problems": [problem_to_dict(problem)],
            }
            result = CliResult(payload=missing_payload, exit_code=1)
            result.error_lines.append(format_problem(problem))
            return result
        schema = _settings_schema_summary(record)
        diagnostics = diagnose_setting_key_mappings([record])
        result = _single_settings_result(record, schema, diagnostics)
        if not options.get("json_output"):
            result.lines = _settings_human_lines(package_id, schema, diagnostics)
        return result
    items = list_package_settings_schemas(records)
    diagnostics = diagnose_setting_key_mappings(records)
    problems = _diagnostic_problems(diagnostics)
    payload: dict[str, Any] = {
        "ok": not problems,
        "count": len(items),
        "packages": items,
        "diagnostics": diagnostics,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output"):
        result.lines.append(f"[xadmin package settings] 发现 {len(items)} 个声明配置 Schema 的包")
        if items:
            rows = [
                (
                    str(item["package_id"]),
                    str(item["name"]),
                    str((item.get("settings_schema") or {}).get("path") or "-"),
                    str((item.get("settings_schema") or {}).get("count", 0)),
                )
                for item in items
            ]
            result.lines.append(format_table(("ID", "名称", "Schema", "条目数"), rows))
        result.lines.append(
            f"键映射：别名 {len(diagnostics['mappings'])} 项，新增键 {len(diagnostics['new_keys'])} 项，"
            f"未建别名存量键 {len(diagnostics['legacy_without_alias'])} 项，冲突 {len(diagnostics['conflicts'])} 项"
        )
    return result


def run_contracts(options: dict[str, Any]) -> CliResult:
    from .contracts import run_contracts_command

    return run_contracts_command(options)


def run_seeds(options: dict[str, Any]) -> CliResult:
    from .seeds import run_seeds_command

    return run_seeds_command(options)


def run_build(options: dict[str, Any]) -> CliResult:
    from .package_build import run_package_build_command

    return run_package_build_command(options)


def run_verify(options: dict[str, Any]) -> CliResult:
    from .package_build import run_package_verify_command

    return run_package_verify_command(options)


def run_upgrade(options: dict[str, Any]) -> CliResult:
    from .package_lifecycle import run_package_upgrade_command

    return run_package_upgrade_command(options)


def run_remove(options: dict[str, Any]) -> CliResult:
    from .package_lifecycle import run_package_remove_command

    return run_package_remove_command(options)


def run_purge(options: dict[str, Any]) -> CliResult:
    from .package_purge import run_package_purge_command

    return run_package_purge_command(options)


def run_restore(options: dict[str, Any]) -> CliResult:
    from .package_purge import run_package_restore_command

    return run_package_restore_command(options)


def run_profile(options: dict[str, Any]) -> CliResult:
    from .package_profile import run_profile_command

    return run_profile_command(options)


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "show": run_show,
    "validate": run_validate,
    "check": run_check,
    "why": run_why,
    "settings": run_settings,
    "create": run_create,
    "contracts": run_contracts,
    "seeds": run_seeds,
    "build": run_build,
    "verify": run_verify,
    "upgrade": run_upgrade,
    "remove": run_remove,
    "purge": run_purge,
    "restore": run_restore,
    "grant": run_grant,
    "revoke": run_revoke,
    "grants": run_grants,
    "profile": run_profile,
}


def run_package_command(action: str, options: dict[str, Any]) -> CliResult:
    """按 action 分发 package 子命令并返回统一结果对象。"""

    handler = _HANDLERS.get(action)
    if handler is None:
        problem = Problem(code="XADM-PKG-001", message=f"未知子命令：{action}")
        return CliResult(
            payload={"ok": False, "problems": [problem_to_dict(problem)]},
            error_lines=[format_problem(problem)],
            exit_code=2,
        )
    return handler(options)
