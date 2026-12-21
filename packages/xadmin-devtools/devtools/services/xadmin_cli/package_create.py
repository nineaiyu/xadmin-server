#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package create`` 实现：生成 v2 ``xadmin.json`` 插件骨架并自检（不访问数据库）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from django.core.management.base import CommandError

from common.core.package import PackageManifest, Problem
from devtools.services.plugins.package_scaffold import (
    build_package_manifest,
    check_manifest,
    manifest_path,
    manifest_payload,
    package_artifacts,
    verify_written_manifest,
)
from devtools.services.plugins.request import (
    PLUGIN_VERSION,
    Artifact,
    PluginNames,
    ScaffoldError,
    ScaffoldRequest,
    parse_names,
)
from devtools.services.plugins.scaffold import (
    default_package_root,
    frontend_page_dir,
    occupied_targets,
    resolve_frontend_root,
    write_artifacts,
)

from .output import CliResult, problem_to_dict, problems_to_error_lines
from .package_adopt import default_host_range

WARNING_MISSING_FRONTEND = (
    "未找到前端仓库根（--frontend-root / XADMIN_CLIENT_DIR / 同级 xadmin-client），本次只生成后端包"
)
#: 显式生成 inprocess 沙箱声明的等价环境变量（--trusted-inprocess 之外的 CI / 脚本等价入口）。
#: 仅影响脚手架生成物（清单 sandbox.mode / 契约模板），不授予运行时权限：严格模式下第三方
#: 仍必须由管理员 ``xadmin package inprocess-opt-in <id>`` 逐包授权（否则只能 subprocess + 隔离）。
TRUSTED_INPROCESS_ENV = "XADMIN_PACKAGE_TRUSTED_INPROCESS"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _trusted_inprocess(options: dict[str, Any]) -> bool:
    """是否显式请求受信 inprocess 模板（默认关闭 → 第三方模板默认 subprocess 安全模式）。"""

    if options.get("trusted_inprocess"):
        return True
    raw = os.environ.get(TRUSTED_INPROCESS_ENV, "").strip().lower()
    return raw in _TRUE_VALUES


def _payload(
    request: ScaffoldRequest | None,
    package_id: str,
    manifest: PackageManifest | None,
    files: list[str],
    problems: list[Problem],
) -> dict[str, Any]:
    manifest_data: dict[str, Any] | None = None
    if manifest is not None:
        manifest_data = manifest_payload(request, manifest) if request is not None else None
    return {
        "ok": not problems,
        "package_id": package_id,
        "files": files,
        "manifest": manifest_data,
        "problems": [problem_to_dict(problem) for problem in problems],
    }


def _failure(
    package_id: str,
    manifest: PackageManifest | None,
    files: list[str],
    problems: list[Problem],
    warning: str | None = None,
    request: ScaffoldRequest | None = None,
) -> CliResult:
    """JSON 失败结果：stdout 仅输出 JSON，问题与告警走 stderr。"""

    error_lines = problems_to_error_lines(problems)
    if warning:
        error_lines.insert(0, warning)
    return CliResult(
        payload=_payload(request, package_id, manifest, files, problems),
        error_lines=error_lines,
        exit_code=1,
    )


def _resolve_template_frontend(options: dict[str, Any], template: str) -> tuple[Path | None, bool, str | None]:
    """按模板解析前端仓根与告警：backend/adapter 强制无前端；widget 缺失即报错；fullstack 前端随包内 ``frontend/``。"""

    if template in ("backend", "adapter"):
        return None, False, None
    if template == "fullstack-runtime":
        if options.get("no_frontend"):
            raise ScaffoldError("fullstack-runtime 模板自带独立前端源码，不能与 --no-frontend 同时使用")
        return None, True, None
    if template == "widget":
        if options.get("no_frontend"):
            raise ScaffoldError("widget 模板需要前端仓库根，不能与 --no-frontend 同时使用")
        root = resolve_frontend_root(str(options.get("frontend_root") or ""))
        if root is None:
            raise ScaffoldError("widget 模板需要前端仓库根（--frontend-root / XADMIN_CLIENT_DIR / 同级 xadmin-client）")
        return root, True, None
    if options.get("no_frontend"):
        return None, False, None
    # 默认 / fullstack：前端源码随插件包内 `frontend/` 分发，不再要求或写入宿主前端仓根。
    return None, True, None


def _build_request(options: dict[str, Any], names: PluginNames) -> tuple[ScaffoldRequest, str | None]:
    raw_path = str(options.get("path") or "")
    package_root = Path(raw_path).expanduser().resolve() if raw_path else default_package_root(names)
    template = str(options.get("template") or "")
    frontend_root, with_frontend, warning = _resolve_template_frontend(options, template)
    request = ScaffoldRequest(
        names=names,
        package_root=package_root,
        frontend_root=frontend_root,
        host=str(options.get("host") or default_host_range()),
        with_frontend=with_frontend,
        with_demo_model=bool(options.get("with_demo_model")),
        template=template,
        trusted_inprocess=_trusted_inprocess(options),
    )
    return request, warning


def _plan_lines(request: ScaffoldRequest, artifacts: list[Artifact], manifest_file: Path) -> list[str]:
    names = request.names
    page_dir = frontend_page_dir(request)
    standalone = request.template == "fullstack-runtime"
    frontend_label = "独立前端源码" if standalone else "前端页"
    frontend_value = page_dir if page_dir is not None else "不生成（--no-frontend 或未找到前端仓根）"
    lines = [
        f"[xadmin package create] 包骨架：{names.package}（组件 {names.component} / 前端目录 {names.frontend_dir}）",
        f"  后端包：{request.package_root}",
        f"  清单：{manifest_file}（xadmin.json，schemaVersion 2）",
        f"  {frontend_label}：{frontend_value}",
        f"  产物 {len(artifacts)} 个文件：",
    ]
    if request.template:
        lines.insert(1, f"  模板：{request.template}")
    lines.extend(f"    - {artifact.path}" for artifact in artifacts)
    return lines


def _module_hint_lines(request: ScaffoldRequest) -> list[str]:
    declarations = build_package_manifest(request).modules
    if not declarations:
        return []
    ids = "、".join(str(declaration.id) for declaration in declarations)
    return [
        f"模块说明：{ids} 级别 optional，standard / core 预设下默认关闭；"
        f"启用：python manage.py xadmin module enable {declarations[0].id}（重启进程生效）。"
    ]


def _trust_note_lines(request: ScaffoldRequest) -> list[str]:
    if request.template in ("", "backend", "fullstack"):
        return [
            "信任模型：宿主源码 Django app 以宿主全权限运行（改动需重启生效）；"
            "清单 permissions / sandbox 仅约束 runtime plugin.py 通道（两条路线二选一，不建议同时启用）。"
        ]
    if request.template == "adapter":
        return [
            "信任模型：宿主源码 Django app（apps.py::ready() 登记，需重启）；不声明 runtime permissions / sandbox。"
        ]
    if request.template == "fullstack-runtime":
        return [
            "信任模型：runtime 插件（热加载，默认无需重启）；--with-demo-model 另含 Django app，需 package install + 重启。"
        ]
    return ["信任模型：前端扩展（bundled，随宿主前端构建）；清单 permissions / sandbox 仅约束 runtime 通道。"]


def _next_steps_lines(request: ScaffoldRequest) -> list[str]:
    names = request.names
    if request.template == "fullstack-runtime":
        out_dir = request.package_root / "dist-ext" / names.frontend_dir / PLUGIN_VERSION
        archive = request.package_root / f"{names.frontend_dir}-{PLUGIN_VERSION}.xadminpkg"
        lines = [
            "下一步（独立前端源码 + 运行时后端插件）：",
            f"  1. 深度校验：python manage.py xadmin package validate {request.package_root} --deep --json",
            f"  2. 构建独立前端扩展：cd {request.package_root} && xadmin-ext frontend --out dist-ext",
            f"  3. 打包一体离线包：python manage.py xadmin package build {request.package_root} "
            f"--frontend-dir {out_dir} --output {archive} --force",
            f"  4. 安装并启用：python manage.py xadmin runtime install {archive} --enable --json",
            f"  5. 严格权限模式：python manage.py xadmin package grant {names.package} extension.register",
            f"  另：python manage.py xadmin dev {request.package_root} --once --json",
        ]
        if request.with_demo_model:
            lines.append(
                f"  Django app 侧：python manage.py xadmin package install {request.package_root}"
                "（首次安装可能输出 pending-restart：重启进程后重跑同一条命令）"
            )
        lines.extend(_trust_note_lines(request))
        lines.extend(_module_hint_lines(request))
        return lines
    lines = [
        "下一步：",
        f"  1. 安装到项目（推荐）：python manage.py xadmin plugin install {request.package_root} "
        "--server-dir . --client-dir ../xadmin-client",
        "     （后端复制到 plugins/、前端 frontend/ 复制到 client/src/extensions/，"
        "安装依赖 → 注册 → migrate → load_init_json + 权限缺口扫描 → doctor）",
        f"  2. 仅后端落库：python manage.py xadmin package install {request.package_root}"
        "（校验 → 可编辑安装 → 写 XADMIN_APPS → migrate → load_init_json + 权限缺口扫描 → doctor）",
        "  3. 首次安装：app 写入 XADMIN_APPS 后若当前进程尚未装配，命令会自动子进程续跑；"
        "若输出 pending-restart，请重启进程后重跑同一条命令。",
        "  4. 重启进程（若安装未自动完成重启）：docker restart xadmin-server xadmin-celery-worker xadmin-celery-heavy",
    ]
    if request.with_frontend:
        lines.append("  5. 前端联调：cd xadmin-client && pnpm dev")
    if request.template in ("backend", "fullstack"):
        lines.append(
            f"  另（runtime 通道）：python manage.py xadmin dev {request.package_root} --once --json；"
            "托管启用见 README「路线 B」（package build → runtime install / --dir 指向运行时根）"
        )
    lines.extend(_trust_note_lines(request))
    lines.extend(_module_hint_lines(request))
    return lines


def _append_warning(result: CliResult, warning: str | None, json_output: bool) -> None:
    if not warning:
        return
    if json_output:
        result.error_lines.insert(0, warning)
    else:
        result.lines.append(warning)


def _finish_dry_run(
    request: ScaffoldRequest,
    artifacts: list[Artifact],
    manifest: PackageManifest,
    warning: str | None,
    json_output: bool,
) -> CliResult:
    target = manifest_path(request)
    problems = check_manifest(manifest, target)
    files = [str(artifact.path) for artifact in artifacts]
    result = CliResult(
        payload=_payload(request, manifest.id, manifest, files, problems),
        exit_code=0 if not problems else 1,
    )
    result.error_lines.extend(problems_to_error_lines(problems))
    _append_warning(result, warning, json_output)
    if json_output or problems:
        return result
    result.lines.extend(_plan_lines(request, artifacts, target))
    result.lines.append("预览模式（--dry-run，未写盘）；确认后去掉 --dry-run 落盘。")
    result.lines.extend(_next_steps_lines(request))
    return result


def _finish_write(
    request: ScaffoldRequest,
    artifacts: list[Artifact],
    manifest: PackageManifest,
    written_files: list[str],
    problems: list[Problem],
    warning: str | None,
    json_output: bool,
) -> CliResult:
    result = CliResult(
        payload=_payload(request, manifest.id, manifest, written_files, problems),
        exit_code=0 if not problems else 1,
    )
    result.error_lines.extend(problems_to_error_lines(problems))
    _append_warning(result, warning, json_output)
    if json_output:
        return result
    result.lines.extend(_plan_lines(request, artifacts, manifest_path(request)))
    result.lines.append(f"已写入 {len(written_files)} 个文件。")
    if problems:
        result.lines.append("清单自检未通过，请按上方问题修正后重新生成。")
        return result
    result.lines.extend(_next_steps_lines(request))
    return result


def _occupied_problem(request: ScaffoldRequest, occupied: list[Path]) -> Problem:
    joined = "、".join(str(path) for path in occupied)
    return Problem(
        code="XADM-PKG-301",
        message=f"目标目录已存在且非空：{joined}（确认覆盖请加 --force）",
        package=request.names.package,
        path=str(occupied[0]),
    )


def run_create(options: dict[str, Any]) -> CliResult:
    """``xadmin package create <name>``：预览 / 生成 v2 包骨架并做清单自检。"""

    json_output = bool(options.get("json_output"))
    try:
        names = parse_names(str(options.get("name") or ""))
        request, warning = _build_request(options, names)
    except ScaffoldError as exc:
        if json_output:
            problem = Problem(code="XADM-PKG-001", message=str(exc))
            return _failure("", None, [], [problem])
        raise CommandError(str(exc)) from exc
    artifacts = package_artifacts(request)
    manifest = build_package_manifest(request)

    if options.get("dry_run"):
        return _finish_dry_run(request, artifacts, manifest, warning, json_output)

    occupied = occupied_targets(request)
    if occupied and not options.get("force"):
        problem = _occupied_problem(request, occupied)
        if json_output:
            return _failure(manifest.id, manifest, [], [problem], warning, request)
        raise CommandError(problem.message)
    try:
        written = write_artifacts(artifacts)
    except OSError as exc:
        problem = Problem(
            code="XADM-PKG-001",
            message=f"写入产物失败：{exc}",
            package=manifest.id,
            path=str(request.package_root),
        )
        if json_output:
            return _failure(manifest.id, manifest, [], [problem], warning, request)
        result = CliResult(
            payload=_payload(request, manifest.id, manifest, [], [problem]),
            error_lines=problems_to_error_lines([problem]),
            exit_code=1,
        )
        _append_warning(result, warning, json_output)
        return result
    problems = verify_written_manifest(manifest_path(request).parent)
    return _finish_write(
        request,
        artifacts,
        manifest,
        [str(path) for path in written],
        problems,
        warning,
        json_output,
    )
