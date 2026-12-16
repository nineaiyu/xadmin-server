#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""统一包 CLI 动作实现：list / show / validate / adopt（只读，不访问数据库）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from common.core import plugin_manifest
from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    Problem,
    discover_package_records,
    legacy_builtin_manifests,
    load_package_manifest,
    manifest_to_dict,
    package_dict,
    v1_manifest_to_package,
    validate_package_manifest,
    validate_package_registry,
)
from common.core.plugin_manifest import PluginManifestError, load_manifest
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .output import CliResult, format_problem, format_table, problem_to_dict, problems_to_error_lines
from .package_create import run_create

_SOURCE_ALIASES = {"builtin-legacy": "legacy-app"}


def _resolve_host(options: dict[str, Any]) -> str:
    host = options.get("host")
    if host:
        return str(host)
    return str(plugin_manifest.host_version() or "").strip()


def _normalize_source(source: Any) -> str | None:
    if not source:
        return None
    text = str(source)
    return _SOURCE_ALIASES.get(text, text)


def _not_found_problem(target: str, label: str = "package") -> Problem:
    return Problem(code="XADM-PKG-301", message=f"未找到 {label}：{target}", package=target)


def _package_table(packages: list[dict[str, Any]]) -> str:
    columns = ("ID", "名称", "版本", "类型", "来源", "APPS", "模块数", "已注册")
    rows = [
        (
            str(item["id"]),
            str(item["name"]),
            str(item["version"]),
            str(item["kind"]),
            str(item["source"]),
            ",".join(str(app) for app in item["apps"]) or "-",
            str(len(item["modules"])),
            "是" if item["registered"] else "否",
        )
        for item in packages
    ]
    return format_table(columns, rows)


def run_list(options: dict[str, Any]) -> CliResult:
    records = discover_package_records()
    problems = validate_package_registry(records, host_version=_resolve_host(options))
    kind = options.get("kind")
    source = _normalize_source(options.get("source"))
    selected = [
        record
        for record in records
        if (not kind or record.manifest.kind == kind) and (not source or record.source == source)
    ]
    packages = [package_dict(record) for record in selected]
    payload = {
        "ok": not problems,
        "count": len(packages),
        "packages": packages,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if options.get("json_output"):
        return result
    if packages:
        result.lines.append(f"[xadmin package list] 发现 {len(packages)} 个包")
        result.lines.append(_package_table(packages))
    else:
        result.lines.append("未发现包（可用 python manage.py xadmin package adopt <app> 派生 v2 清单）")
    return result


def _show_lines(dto: dict[str, Any]) -> list[str]:
    sdk = dto["sdk"]
    lines = [
        f"[xadmin package show] {dto['id']}",
        f"名称：{dto['name']}",
        f"版本：{dto['version']}",
        f"类型：{dto['kind']}",
        f"来源：{dto['source']}",
        f"入口：{dto['entry'] or '-'}",
        f"清单：{dto['manifest_path'] or '-'}",
        f"宿主约束：{dto['host'] or '-'}",
        f"SDK：backend={sdk['backend'] or '-'}，frontend={sdk['frontend'] or '-'}",
        f"APPS：{','.join(str(app) for app in dto['apps']) or '-'}",
        f"已注册：{'是' if dto['registered'] else '否'}",
    ]
    if dto["description"]:
        lines.append(f"描述：{dto['description']}")
    modules = dto["modules"]
    if not modules:
        lines.append("模块：（无）")
        return lines
    rows = [
        (
            str(module["id"]),
            str(module["name"]),
            str(module["level"]),
            ",".join(str(dep) for dep in module["depends"]) or "-",
            str(module["owner"] or "-"),
        )
        for module in modules
    ]
    lines.append(format_table(("模块ID", "名称", "等级", "依赖", "归属"), rows))
    return lines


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
    payload: dict[str, Any] = {"ok": True, "package": dto, "modules": dto["modules"], "problems": []}
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_show_lines(dto))
    return result


def _validate_single_path(raw_path: str, host: str) -> tuple[list[Problem], int]:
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
    return mapped, 1


def run_validate(options: dict[str, Any]) -> CliResult:
    host = _resolve_host(options)
    raw_path = options.get("path")
    if raw_path:
        problems, checked = _validate_single_path(str(raw_path), host)
        target_label = str(raw_path)
    else:
        records = discover_package_records()
        problems = validate_package_registry(records, host_version=host)
        checked = len(records)
        target_label = "注册表"
    payload = {
        "ok": not problems,
        "checked": checked,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output"):
        status = "通过" if not problems else "失败"
        result.lines.append(
            f"[xadmin package validate] {target_label}：校验 {checked} 个，问题 {len(problems)} 个（{status}）"
        )
    return result


def _find_legacy_manifest(app: str) -> PackageManifest | None:
    for manifest in legacy_builtin_manifests():
        if manifest.id == app or app in manifest.backend.apps:
            return manifest
    return None


def _write_manifest_file(target: Path, manifest_dict: dict[str, Any]) -> str | None:
    content = json.dumps(manifest_dict, ensure_ascii=False, indent=2) + "\n"
    try:
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        return str(exc)
    return None


def _adopt_summary_lines(
    manifest_dict: dict[str, Any],
    title: str = "[xadmin package adopt] 清单草案摘要",
) -> list[str]:
    modules = manifest_dict["modules"]
    module_ids = ",".join(str(module["id"]) for module in modules) or "-"
    apps = ",".join(str(app) for app in manifest_dict["backend"]["apps"]) or "-"
    seeds = ",".join(str(seed) for seed in manifest_dict["seeds"]) or "-"
    return [
        title,
        f"ID：{manifest_dict['id']}",
        f"名称：{manifest_dict['name']}",
        f"版本：{manifest_dict['version']}",
        f"类型：{manifest_dict['kind']}",
        f"APPS：{apps}",
        f"模块（{len(modules)}）：{module_ids}",
        f"seeds：{seeds}",
    ]


def _write_adopt_result(
    manifest: PackageManifest,
    manifest_dict: dict[str, Any],
    target: Path,
    force: bool,
) -> list[Problem]:
    if target.exists() and not force:
        return [
            Problem(
                code="XADM-PKG-301",
                message=f"输出路径已存在：{target}（使用 --force 覆盖）",
                package=manifest.id,
                path=str(target),
            )
        ]
    write_error = _write_manifest_file(target, manifest_dict)
    if write_error:
        return [
            Problem(
                code="XADM-PKG-001",
                message=f"写入清单失败：{write_error}",
                package=manifest.id,
                path=str(target),
            )
        ]
    return []


def run_adopt(options: dict[str, Any]) -> CliResult:
    app = str(options.get("app") or "")
    manifest = _find_legacy_manifest(app)
    if manifest is None:
        problem = _not_found_problem(app, label="可派生清单的 app")
        payload = {
            "ok": False,
            "package_id": app,
            "manifest": None,
            "written": None,
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result
    manifest_dict = manifest_to_dict(manifest)
    output = options.get("output")
    written: str | None = None
    problems: list[Problem] = []
    if output:
        target = Path(str(output))
        problems = _write_adopt_result(manifest, manifest_dict, target, bool(options.get("force")))
        if not problems:
            written = str(target)
    payload = {
        "ok": not problems,
        "package_id": manifest.id,
        "manifest": manifest_dict,
        "written": written,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if options.get("json_output"):
        return result
    result.lines.extend(_adopt_summary_lines(manifest_dict))
    if written:
        result.lines.append(f"已写入：{written}")
    elif not output:
        result.lines.append("预览模式（未写盘）；使用 --output <path> 写入清单文件")
        result.lines.append(json.dumps(manifest_dict, ensure_ascii=False, indent=2))
    return result


def _v1_error_code(message: str) -> str:
    markers = ("未找到", "存在多个", "无法读取", "不是合法 JSON")
    return "XADM-PKG-101" if any(marker in message for marker in markers) else "XADM-PKG-102"


def run_migrate_plugin(options: dict[str, Any]) -> CliResult:
    raw_path = str(options.get("path") or "")
    try:
        loaded = load_manifest(Path(raw_path))
    except PluginManifestError as exc:
        problem = Problem(code=_v1_error_code(str(exc)), message=str(exc), path=raw_path)
        payload = {
            "ok": False,
            "package_id": "",
            "manifest": None,
            "written": None,
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result
    manifest = v1_manifest_to_package(loaded)
    manifest_dict = manifest_to_dict(manifest)
    manifest_file = str(Path(loaded.root) / plugin_manifest.MANIFEST_FILENAME)
    problems = [
        Problem(
            code=problem.code,
            message=problem.message,
            package=problem.package,
            module=problem.module,
            path=problem.path or manifest_file,
        )
        for problem in validate_package_manifest(
            manifest,
            host_version=_resolve_host(options),
            sdk_backend_version=PLUGIN_SDK_VERSION,
        )
    ]
    output = options.get("output")
    written: str | None = None
    if output and not problems:
        target = Path(str(output))
        problems = _write_adopt_result(manifest, manifest_dict, target, bool(options.get("force")))
        if not problems:
            written = str(target)
    payload = {
        "ok": not problems,
        "package_id": manifest.id,
        "manifest": manifest_dict,
        "written": written,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if options.get("json_output"):
        return result
    result.lines.extend(_adopt_summary_lines(manifest_dict, "[xadmin package migrate-plugin] 清单草案摘要"))
    if written:
        result.lines.append(f"已写入：{written}")
    elif not output and not problems:
        result.lines.append("预览模式（未写盘）；使用 --output <path> 写入清单文件")
        result.lines.append(json.dumps(manifest_dict, ensure_ascii=False, indent=2))
    return result


def run_contracts(options: dict[str, Any]) -> CliResult:
    from .contracts import run_contracts_command

    return run_contracts_command(options)


def run_seeds(options: dict[str, Any]) -> CliResult:
    from .seeds import run_seeds_command

    return run_seeds_command(options)


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "list": run_list,
    "show": run_show,
    "validate": run_validate,
    "adopt": run_adopt,
    "migrate-plugin": run_migrate_plugin,
    "create": run_create,
    "contracts": run_contracts,
    "seeds": run_seeds,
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
