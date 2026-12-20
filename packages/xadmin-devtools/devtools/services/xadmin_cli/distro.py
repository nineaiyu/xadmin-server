#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin distro plan / build / verify / apply``：Distro 锁规划、写出、漂移校验与消费端.

问题码：输出已存在 ``XADM-PKG-421``（与 ``package build`` / ``adopt`` 同语义）、
锁文件非法 ``XADM-PKG-406``、锁漂移 / 运行期不一致 ``XADM-PKG-438``、模块组合非法 ``XADM-PKG-103``、
消费端缺制品 ``XADM-PKG-401``。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from common.core.modules import DEFAULT_PRESET, module_index, official_package_manifests, preview_modules
from common.core.modules.specs import detached_manifests, resolve_module_set
from common.core.package import (
    Problem,
    assemble_installed_apps,
    disabled_package_ids,
    discover_package_records,
    host_version,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .distro_apply import run_apply
from .distro_bundle import export_bundle, inspect_bundle
from .distro_lock import (
    build_lock_dto,
    lock_drift,
    lock_to_text,
    parse_override_list,
    select_official_packages,
    validate_lock_payload,
)
from .distro_runtime import reconcile_runtime
from .output import CliResult, format_problem, format_table, problem_to_dict, problems_to_error_lines


def _resolve_host(options: dict[str, Any]) -> str:
    host = options.get("host")
    if host:
        return str(host).strip()
    return str(host_version() or "").strip()


def _resolve_lock_modules(
    preset: str,
    enable: list[str],
    disable: list[str],
    package_disable: list[str] | None,
) -> tuple[Any, list[str]]:
    """按 CLI 选项解析模块组合；``package_disable`` 为空表示沿用当前配置。"""

    if package_disable is None:
        resolution = preview_modules(preset=preset, enable=tuple(enable), disable=tuple(disable))
        return resolution, sorted(disabled_package_ids())
    assemble_installed_apps(
        official_package_manifests(),
        [],
        disabled_packages=package_disable,
        debug=False,
        debug_dev=False,
        auto_demo_seed=False,
    )
    detached = detached_manifests(official_package_manifests(), package_disable)
    resolution = resolve_module_set(module_index(), preset, tuple(enable), tuple(disable), detached)
    return resolution, sorted(package_disable)


def _compute_lock(options: dict[str, Any]) -> tuple[dict[str, Any] | None, list[Problem]]:
    preset = str(options.get("preset") or DEFAULT_PRESET).strip().lower()
    enable = parse_override_list(options.get("enable"))
    disable = parse_override_list(options.get("disable"))
    raw_package_disable = options.get("package_disable")
    package_disable = None if raw_package_disable is None else parse_override_list(raw_package_disable)
    try:
        resolution, package_disable_ids = _resolve_lock_modules(preset, enable, disable, package_disable)
    except ImproperlyConfigured as exc:
        prefix = "包摘除配置非法" if "PACKAGE_DISABLE" in str(exc) else "模块组合非法"
        problem = Problem(code="XADM-PKG-103", message=f"{prefix}：{exc}")
        return None, [problem]
    packages = select_official_packages(discover_package_records(), resolution.enabled, package_disable_ids)
    lock = build_lock_dto(
        preset=preset,
        host_version=_resolve_host(options),
        sdk_backend=PLUGIN_SDK_VERSION,
        enabled=resolution.enabled,
        disabled=resolution.disabled,
        enable_overrides=enable,
        disable_overrides=disable,
        packages=packages,
        package_disable=package_disable_ids,
    )
    return lock, []


def _plan_lines(lock: dict[str, Any], title: str = "[xadmin distro plan]") -> list[str]:
    modules = lock["modules"]
    packages = lock["packages"]
    lines = [
        f"{title} preset={lock['preset']} host={lock['hostVersion'] or '-'}",
        f"SDK：backend={lock['sdk']['backend']}",
        f"模块：启用 {len(modules['enabled'])} 个，停用 {len(modules['disabled'])} 个",
        f"启用模块：{', '.join(modules['enabled']) or '-'}",
    ]
    if modules["disabled"]:
        lines.append(f"停用模块：{', '.join(modules['disabled'])}")
    if lock.get("packageDisable"):
        lines.append(f"摘除官方包：{', '.join(lock['packageDisable'])}")
    if packages:
        rows = [
            (
                str(item["id"]),
                str(item["version"]),
                str(item["kind"]),
                ",".join(str(module) for module in item["modules"]) or "-",
                str(item["checksum"])[:12],
            )
            for item in packages
        ]
        lines.append(format_table(("ID", "版本", "类型", "模块", "指纹"), rows))
    else:
        lines.append("未选中任何官方包")
    return lines


def _verify_lines(
    lock: dict[str, Any],
    raw_path: str,
    *,
    runtime_dir: str = "",
    runtime_info: dict[str, Any] | None = None,
) -> list[str]:
    modules = lock["modules"]
    lines = [
        f"[xadmin distro verify] {raw_path}：通过",
        f"preset={lock['preset']} host={lock['hostVersion'] or '-'}",
        f"模块：启用 {len(modules['enabled'])} 个，停用 {len(modules['disabled'])} 个",
        f"包：{len(lock['packages'])} 个（与当前清单一致）",
    ]
    if lock.get("packageDisable"):
        lines.append(f"摘除官方包：{', '.join(lock['packageDisable'])}")
    if runtime_dir and runtime_info is not None:
        lines.append(
            f"运行时根：{runtime_dir}（{runtime_info.get('enabled_source')} 启用 {len(runtime_info.get('enabled_packages') or [])} 个包；"
            f"模块 {len(runtime_info.get('modules_enabled') or [])} 个，与锁一致）"
        )
    return lines


def run_plan(options: dict[str, Any]) -> CliResult:
    """``xadmin distro plan``：解析模块组合并输出锁计划（不写盘）。"""

    lock, problems = _compute_lock(options)
    payload = {
        "ok": not problems,
        "lock": lock,
        "problems": [problem_to_dict(problem) for problem in problems],
        "output": None,
    }
    result = CliResult(payload=payload, exit_code=0 if not problems else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output") and lock is not None:
        result.lines.extend(_plan_lines(lock))
    return result


def _build_failure(lock: dict[str, Any] | None, problems: list[Problem]) -> CliResult:
    payload = {
        "ok": False,
        "lock": lock,
        "problems": [problem_to_dict(problem) for problem in problems],
        "output": None,
    }
    return CliResult(payload=payload, error_lines=problems_to_error_lines(problems), exit_code=1)


def run_build(options: dict[str, Any]) -> CliResult:
    """``xadmin distro build --output <path>``：生成并写出 ``xadmin.lock``。"""

    output = str(options.get("output") or "")
    if not output:
        return _build_failure(None, [Problem(code="XADM-PKG-001", message="缺少 --output 输出路径")])
    lock, problems = _compute_lock(options)
    if problems or lock is None:
        return _build_failure(lock, problems)
    target = Path(output)
    if target.exists() and not bool(options.get("force")):
        problem = Problem(
            code="XADM-PKG-421",
            message=f"锁文件已存在：{target}（使用 --force 覆盖）",
            path=str(target),
        )
        return _build_failure(lock, [problem])
    try:
        target.write_text(lock_to_text(lock), encoding="utf-8")
    except OSError as exc:
        problem = Problem(code="XADM-PKG-001", message=f"写入锁文件失败：{exc}", path=str(target))
        return _build_failure(lock, [problem])
    payload = {"ok": True, "lock": lock, "problems": [], "output": str(target)}
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_plan_lines(lock, title="[xadmin distro build] 已写出锁文件"))
        result.lines.append(f"输出：{target}")
    return result


def _verify_failure(lock: dict[str, Any] | None, drift: list[str], problems: list[Problem]) -> CliResult:
    payload = {
        "ok": False,
        "lock": lock,
        "drift": list(drift),
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, error_lines=problems_to_error_lines(problems), exit_code=1)
    result.error_lines.extend(f"[drift] {item}" for item in drift)
    return result


def _read_lock(lock_path: Path) -> tuple[dict[str, Any] | None, list[Problem]]:
    problem_path = str(lock_path)
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, [Problem(code="XADM-PKG-406", message=f"无法读取锁文件：{exc}", path=problem_path)]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, [Problem(code="XADM-PKG-406", message=f"锁文件不是合法 JSON：{exc}", path=problem_path)]
    errors = validate_lock_payload(data)
    if errors or not isinstance(data, dict):
        message = "锁文件结构非法：" + "；".join(errors or ["顶层必须是 JSON 对象"])
        return None, [Problem(code="XADM-PKG-406", message=message, path=problem_path)]
    return data, []


def lock_drift_problems(lock: dict[str, Any], raw_path: str) -> tuple[list[str], list[Problem]]:
    """按锁内配置重算并与当前清单比对，返回 ``(drift_lines, problems)``（verify / apply 共用）。"""

    overrides = lock.get("overrides") or {}
    expected, compute_problems = _compute_lock(
        {
            "preset": lock.get("preset"),
            "enable": overrides.get("enable"),
            "disable": overrides.get("disable"),
            "host": lock.get("hostVersion"),
            "package_disable": lock.get("packageDisable") or [],
        }
    )
    if compute_problems or expected is None:
        return [], compute_problems
    drift = lock_drift(lock, expected)
    if not drift:
        return [], []
    problem = Problem(
        code="XADM-PKG-438",
        message=(
            f"锁文件与当前清单/模块集合漂移（{len(drift)} 项）；"
            f"请重新执行 python manage.py xadmin distro build --output {raw_path} --force"
        ),
        path=raw_path,
    )
    return drift, [problem]


def run_verify(options: dict[str, Any]) -> CliResult:
    """``xadmin distro verify <lock_path> [--runtime-dir <dir>]``：按锁内配置重算并对比漂移."""

    raw_path = str(options.get("lock_path") or "")
    lock, problems = _read_lock(Path(raw_path))
    if lock is None:
        return _verify_failure(None, [], problems)
    drift, drift_problems = lock_drift_problems(lock, raw_path)
    if drift_problems:
        return _verify_failure(lock, drift, drift_problems)
    runtime_dir = str(options.get("runtime_dir") or "").strip()
    runtime_info: dict[str, Any] | None = None
    if runtime_dir:
        runtime_info, runtime_drift = reconcile_runtime(lock, runtime_dir)
        if runtime_drift:
            problem = Problem(
                code="XADM-PKG-438",
                message=f"锁与运行时根 / 生效模块漂移（{len(runtime_drift)} 项）；请对齐运行时根或重新生成锁",
                path=runtime_dir,
            )
            result = _verify_failure(lock, runtime_drift, [problem])
            result.payload["runtime_dir"] = runtime_dir
            result.payload["runtime"] = runtime_info
            return result
    payload: dict[str, Any] = {"ok": True, "lock": lock, "drift": [], "problems": []}
    if runtime_info is not None:
        payload["runtime_dir"] = runtime_dir
        payload["runtime"] = runtime_info
    result = CliResult(payload=payload)
    if not options.get("json_output"):
        result.lines.extend(_verify_lines(lock, raw_path, runtime_dir=runtime_dir, runtime_info=runtime_info))
    return result


def _export_lines(payload: dict[str, Any]) -> list[str]:
    lines = [
        f"[xadmin distro export] 已写出离线介质：{payload.get('output')}",
        f"sha256：{payload.get('sha256')}",
        f"大小：{payload.get('bytes')} 字节",
        f"文件：{len(payload.get('files') or [])} 个",
    ]
    lines.extend(f"    - {path}" for path in payload.get("files") or [])
    lines.append(f"制品：{len(payload.get('artifacts') or [])} 个")
    lines.extend(f"  告警：{warning}" for warning in payload.get("warnings") or [])
    return lines


def run_export(options: dict[str, Any]) -> CliResult:
    """``xadmin distro export <lock> --output <tar.gz> [--artifacts <dir>]``：导出离线介质。"""

    lock_path = str(options.get("lock_path") or "")
    output = str(options.get("output") or "")
    missing: list[Problem] = []
    if not lock_path:
        missing.append(Problem(code="XADM-PKG-001", message="缺少锁文件路径"))
    if not output:
        missing.append(Problem(code="XADM-PKG-001", message="缺少 --output 输出路径"))
    if missing:
        payload = {
            "ok": False,
            "output": None,
            "sha256": None,
            "bytes": 0,
            "files": [],
            "artifacts": [],
            "lock": None,
            "problems": [problem_to_dict(problem) for problem in missing],
        }
        return CliResult(payload=payload, error_lines=problems_to_error_lines(missing), exit_code=1)
    result = export_bundle(lock_path, output, options.get("artifacts"), force=bool(options.get("force")))
    if not options.get("json_output") and result.exit_code == 0:
        result.lines.extend(_export_lines(result.payload))
    return result


def _inspect_lines(payload: dict[str, Any]) -> list[str]:
    lock = payload.get("lock") or {}
    lines = [
        f"[xadmin distro inspect] {payload.get('bundle')}：通过",
        f"preset={lock.get('preset') or '-'} host={lock.get('hostVersion') or '-'}",
        f"模块：启用 {len(lock.get('enabledModules') or [])} 个，停用 {len(lock.get('disabledModules') or [])} 个",
        f"包：{lock.get('packageCount', 0)} 个",
        f"文件：{len(payload.get('files') or [])} 个（摘要与大小一致）",
        f"制品：{len(payload.get('artifacts') or [])} 个",
    ]
    lines.extend(
        f"    - {item.get('path')}（{item.get('size')} 字节）"
        for item in payload.get("artifacts") or []
        if isinstance(item, dict)
    )
    return lines


def run_inspect(options: dict[str, Any]) -> CliResult:
    """``xadmin distro inspect <bundle>``：只读检视离线介质并校验摘要与锁结构。"""

    bundle_path = str(options.get("bundle_path") or "")
    if not bundle_path:
        problem = Problem(code="XADM-PKG-001", message="缺少离线介质路径")
        payload = {
            "ok": False,
            "bundle": "",
            "sha256": None,
            "bytes": 0,
            "lock": None,
            "packages": [],
            "artifacts": [],
            "files": [],
            "verified": False,
            "problems": [problem_to_dict(problem)],
        }
        return CliResult(payload=payload, error_lines=problems_to_error_lines([problem]), exit_code=1)
    result = inspect_bundle(bundle_path)
    if not options.get("json_output") and result.exit_code == 0:
        result.lines.extend(_inspect_lines(result.payload))
    return result


_HANDLERS: dict[str, Callable[[dict[str, Any]], CliResult]] = {
    "plan": run_plan,
    "build": run_build,
    "verify": run_verify,
    "export": run_export,
    "inspect": run_inspect,
    "apply": run_apply,
}


def run_distro_command(action: str, options: dict[str, Any]) -> CliResult:
    """按 action 分发 distro 子命令并返回统一结果对象。"""

    handler = _HANDLERS.get(action)
    if handler is None:
        problem = Problem(code="XADM-PKG-001", message=f"未知子命令：{action}")
        payload = {"ok": False, "lock": None, "drift": [], "problems": [problem_to_dict(problem)]}
        return CliResult(payload=payload, error_lines=[format_problem(problem)], exit_code=2)
    return handler(options)
