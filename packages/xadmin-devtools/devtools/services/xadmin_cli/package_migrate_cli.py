#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package migrate-plugin`` 命令：读取 v1 ``plugin.json``、校验并输出 v2 ``xadmin.json``。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common.core.package import (
    PackageManifest,
    Problem,
    host_version,
    manifest_to_dict,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .output import CliResult, problem_to_dict, problems_to_error_lines
from .package_adopt import write_manifest_output
from .package_migrate import MigrateError, parse_v1_manifest

V1_MANIFEST_FILENAME = "plugin.json"


def _locate_source(raw: str) -> Path:
    path = Path(raw).expanduser()
    if path.is_file():
        return path.resolve()
    if path.is_dir():
        direct = path / V1_MANIFEST_FILENAME
        if direct.is_file():
            return direct.resolve()
        nested = sorted(path.glob(f"*/{V1_MANIFEST_FILENAME}"))
        if len(nested) == 1:
            return nested[0].resolve()
        if len(nested) > 1:
            names = "、".join(item.parent.name for item in nested)
            raise MigrateError(
                "XADM-PKG-101",
                f"{path} 下存在多个 {V1_MANIFEST_FILENAME}（候选：{names}），请传入包目录或清单文件本身",
                str(path),
            )
    raise MigrateError("XADM-PKG-301", f"未找到 v1 清单 {V1_MANIFEST_FILENAME}：{raw}", str(path))


def _read_source(file: Path) -> dict[str, Any]:
    try:
        raw = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise MigrateError("XADM-PKG-101", f"无法读取 {file}：{exc}", str(file)) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MigrateError("XADM-PKG-101", f"{file} 不是合法 JSON：{exc}", str(file)) from exc
    if not isinstance(data, dict):
        raise MigrateError("XADM-PKG-102", f"{file} 顶层必须是 JSON 对象", str(file))
    return data


def _failure_payload(
    source: str | None,
    package_id: str,
    manifest_data: dict[str, Any] | None,
    diff: dict[str, str],
    warnings: list[str],
    problems: list[Problem],
    output: str | None = None,
) -> CliResult:
    payload: dict[str, Any] = {
        "ok": False,
        "action": "migrate-plugin",
        "source": source,
        "package_id": package_id,
        "output": output,
        "written": None,
        "files": [],
        "manifest": manifest_data,
        "diff": diff,
        "warnings": warnings,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    error_lines = [f"[warning] {item}" for item in warnings] + problems_to_error_lines(problems)
    return CliResult(payload=payload, error_lines=error_lines, exit_code=1)


def _human_lines(
    source: str,
    manifest: PackageManifest,
    manifest_data: dict[str, Any],
    diff: dict[str, str],
    written: str | None,
) -> list[str]:
    lines = [
        f"[xadmin package migrate-plugin] {source} → {manifest.id}",
        f"  名称：{manifest.name}",
        f"  版本：{manifest.version}",
        f"  APPS：{','.join(manifest.backend.apps) or '-'}",
        f"  模块：{','.join(module.id for module in manifest.modules) or '-'}",
        f"  前端扩展：{manifest.frontend.extensions or '-'}",
        "字段映射：",
        *(f"  {key} → {value}" for key, value in diff.items()),
        "清单草案（xadmin.json，schemaVersion 2）：",
        json.dumps(manifest_data, ensure_ascii=False, indent=2, sort_keys=True),
    ]
    if written:
        lines.append(f"已写入：{written}（原 v1 清单保持不动）")
        lines.append(f"下一步：python manage.py xadmin package validate {written} --deep")
    else:
        lines.append("预览模式（未写盘）；确认后加 --output <路径> 写入。")
        lines.append("下一步：python manage.py xadmin package validate <输出路径> --deep")
    return lines


def run_migrate_plugin(options: dict[str, Any]) -> CliResult:
    """``xadmin package migrate-plugin <path>``：v1 清单预览 / 写出 v2 清单。"""

    raw_path = str(options.get("path") or "").strip()
    json_output = bool(options.get("json_output"))
    output_raw = str(options.get("output") or "").strip()
    output_path = Path(output_raw).expanduser().resolve() if output_raw else None
    output_text = str(output_path) if output_path is not None else None
    if not raw_path:
        problem = Problem(code="XADM-PKG-301", message="migrate-plugin 路径不能为空")
        return _failure_payload(None, "", None, {}, [], [problem], output_text)
    source_text = str(Path(raw_path).expanduser())
    try:
        source_file = _locate_source(raw_path)
        data = _read_source(source_file)
        outcome = parse_v1_manifest(data, source_file)
    except MigrateError as exc:
        return _failure_payload(source_text, "", None, {}, [], [exc.problem], output_text)
    manifest = outcome.manifest
    manifest_data = manifest_to_dict(manifest)
    warnings = list(outcome.warnings)
    source_text = str(source_file)
    problems = validate_package_manifest(
        manifest,
        host_version=host_version(),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    if problems:
        return _failure_payload(source_text, manifest.id, manifest_data, outcome.diff, warnings, problems, output_text)
    written: str | None = None
    if output_path is not None:
        if output_path == source_file:
            problem = Problem(
                code="XADM-PKG-409",
                message="输出路径不能与源 v1 清单相同（不改写原文件）",
                package=manifest.id,
                path=source_text,
            )
            return _failure_payload(
                source_text, manifest.id, manifest_data, outcome.diff, warnings, [problem], output_text
            )
        write_problem = write_manifest_output(
            output_path,
            manifest_data,
            manifest.id,
            force=bool(options.get("force")),
        )
        if write_problem is not None:
            return _failure_payload(
                source_text, manifest.id, manifest_data, outcome.diff, warnings, [write_problem], output_text
            )
        written = str(output_path)
    payload: dict[str, Any] = {
        "ok": True,
        "action": "migrate-plugin",
        "source": source_text,
        "package_id": manifest.id,
        "output": output_text,
        "written": written,
        "files": [written] if written else [],
        "manifest": manifest_data,
        "diff": outcome.diff,
        "warnings": warnings,
        "problems": [],
    }
    result = CliResult(payload=payload, error_lines=[f"[warning] {item}" for item in warnings])
    if not json_output:
        result.lines.extend(_human_lines(source_text, manifest, manifest_data, outcome.diff, written))
    return result
