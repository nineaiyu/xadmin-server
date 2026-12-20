#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package profile list|show``：包级 profile 快捷档的只读查询与装配校验。

问题码：未知 profile / 映射校验失败 ``XADM-PKG-103``（与 ``distro`` 模块组合非法同码），
官方清单不可用沿用清单加载错误码（``XADM-PKG-101`` 等）。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from common.core.package import (
    PackageManifest,
    PackageManifestError,
    Problem,
    list_package_profiles,
    load_official_packages,
    profile_env,
    resolve_package_profile,
    validate_package_profile,
)

from .output import CliResult, format_problem, format_table, problem_to_dict, problems_to_error_lines

_PROFILE_PROBLEM_CODE = "XADM-PKG-103"


def add_profile_parser(actions: Any, add_json_flag: Callable[[Any], None]) -> None:
    """向 ``package`` 子命令组注册 ``profile list / show``。"""

    parser = actions.add_parser("profile", help="包级 profile 快捷档：list / show")
    profile_actions = parser.add_subparsers(dest="profile_action", required=True, metavar="<profile_action>")
    list_parser = profile_actions.add_parser("list", help="列出全部 profile、禁用包与校验结果")
    add_json_flag(list_parser)
    show_parser = profile_actions.add_parser("show", help="展示单个 profile 的禁用包、环境变量与校验结果")
    show_parser.add_argument("name", metavar="name", help="profile 名称（full / standard / minimal）")
    add_json_flag(show_parser)


def _load_manifests() -> tuple[tuple[PackageManifest, ...], list[Problem]]:
    """加载官方包清单；清单不可用时转为 ``Problem``（仍输出静态 profile 映射）。"""

    project_dir = str(getattr(settings, "PROJECT_DIR", "") or "")
    try:
        return load_official_packages(project_dir), []
    except PackageManifestError as exc:
        return (), [Problem(code=exc.code, message=str(exc), path=project_dir)]


def _profile_problems(name: str, manifests: Sequence[PackageManifest]) -> list[Problem]:
    try:
        validate_package_profile(name, manifests)
    except ImproperlyConfigured as exc:
        return [Problem(code=_PROFILE_PROBLEM_CODE, message=str(exc))]
    except PackageManifestError as exc:
        return [Problem(code=exc.code, message=str(exc))]
    return []


def _profile_dto(
    name: str,
    manifests: Sequence[PackageManifest],
    manifest_problems: Sequence[Problem],
) -> tuple[dict[str, Any], list[Problem]]:
    disabled = list(resolve_package_profile(name))
    problems = list(manifest_problems) or _profile_problems(name, manifests)
    dto: dict[str, Any] = {
        "name": name,
        "disabled": disabled,
        "env": profile_env(name),
        "ok": not problems,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    return dto, problems


def _unique_problems(problems: Sequence[Problem]) -> list[Problem]:
    return list(dict.fromkeys(problems))


def _show_lines(dto: dict[str, Any]) -> list[str]:
    disabled = "、".join(str(item) for item in dto["disabled"]) or "（无）"
    env = dto["env"]
    return [
        f"[xadmin package profile show] {dto['name']}",
        f"禁用包：{disabled}",
        f"PACKAGE_DISABLE={env['PACKAGE_DISABLE']}",
        f"VITE_PACKAGE_DISABLE={env['VITE_PACKAGE_DISABLE']}",
        f"校验：{'通过' if dto['ok'] else '失败'}（问题 {len(dto['problems'])} 个）",
    ]


def run_profile_list(options: dict[str, Any]) -> CliResult:
    """列出全部包级 profile：禁用包清单、环境变量与装配校验结果。"""

    manifests, manifest_problems = _load_manifests()
    entries = [_profile_dto(name, manifests, manifest_problems) for name in list_package_profiles()]
    profiles = [dto for dto, _problems in entries]
    problems = _unique_problems([problem for _dto, items in entries for problem in items])
    ok = not problems
    payload: dict[str, Any] = {
        "ok": ok,
        "count": len(profiles),
        "profiles": profiles,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    result = CliResult(payload=payload, exit_code=0 if ok else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if options.get("json_output"):
        return result
    rows = [
        (
            str(dto["name"]),
            "、".join(str(item) for item in dto["disabled"]) or "-",
            str(dto["env"]["PACKAGE_DISABLE"]),
            str(dto["env"]["VITE_PACKAGE_DISABLE"]),
            "通过" if dto["ok"] else "失败",
        )
        for dto in profiles
    ]
    result.lines.append(f"[xadmin package profile list] 共 {len(profiles)} 个 profile")
    result.lines.append(format_table(("PROFILE", "禁用包", "PACKAGE_DISABLE", "VITE_PACKAGE_DISABLE", "校验"), rows))
    return result


def run_profile_show(options: dict[str, Any]) -> CliResult:
    """展示单个 profile 的禁用包清单、环境变量与装配校验结果。"""

    name = str(options.get("name") or "").strip()
    try:
        resolve_package_profile(name)
    except ImproperlyConfigured as exc:
        problem = Problem(code=_PROFILE_PROBLEM_CODE, message=str(exc))
        payload: dict[str, Any] = {
            "ok": False,
            "profile": None,
            "problems": [problem_to_dict(problem)],
        }
        result = CliResult(payload=payload, exit_code=1)
        result.error_lines.append(format_problem(problem))
        return result
    manifests, manifest_problems = _load_manifests()
    dto, problems = _profile_dto(name, manifests, manifest_problems)
    payload = {"ok": dto["ok"], "profile": dto, "problems": dto["problems"]}
    result = CliResult(payload=payload, exit_code=0 if dto["ok"] else 1)
    result.error_lines.extend(problems_to_error_lines(problems))
    if not options.get("json_output"):
        result.lines.extend(_show_lines(dto))
    return result


def run_profile_command(options: dict[str, Any]) -> CliResult:
    """按 ``profile_action`` 分发 ``profile list / show``。"""

    action = str(options.get("profile_action") or "")
    if action == "list":
        return run_profile_list(options)
    if action == "show":
        return run_profile_show(options)
    problem = Problem(code="XADM-PKG-001", message=f"未知子命令：profile {action}".strip())
    return CliResult(
        payload={"ok": False, "problems": [problem_to_dict(problem)]},
        error_lines=[format_problem(problem)],
        exit_code=2,
    )
