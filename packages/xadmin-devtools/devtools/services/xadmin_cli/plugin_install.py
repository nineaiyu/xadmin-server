#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin plugin install``：源码插件获取 → 复制到 server/client → 配置与后端安装 → 台账/重启."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from common.core.package import PackageManifest, Problem

from .output import CliResult, problem_to_dict, problems_to_error_lines
from .package_install_notice import restart_hint
from .plugin_config import (
    PluginConfigError,
    enable_modules,
    enable_official_package,
    find_config,
)
from .plugin_dependencies import DependencyPlan, resolve_plugin_dependencies
from .plugin_install_support import (
    _backend_destination,
    _backend_install_command,
    _child_diagnostics,
    _conflict_failure,
    _dependency_summary,
    _dry_run_result,
    _error_from_child,
    _failure,
    _frontend_info,
    _load_and_validate,
    _parse_child_payload,
    _problem,
    _restart_spec,
    _rollback_install,
    run_restart,
)
from .plugin_ledger import (
    PluginLedgerError,
    hash_tree,
    install_directory,
    load_ledger,
    save_ledger,
    utc_now_iso,
)
from .plugin_paths import PluginCommandError, resolve_client_dir, resolve_server_dir
from .plugin_source import PluginSourceError, resolve_source


def _run_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: int = 600,
    pythonpath: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("DJANGO_SETTINGS_MODULE", None)
    env["XADMIN_PROCESS_ROLE"] = "cli"
    if pythonpath is not None:
        # 新装官方源码插件首次落位时尚未 editable 安装；先让子进程从落位目录导入 app，
        # 否则 Django 启动装配会因 ModuleNotFoundError 无法进入 install 步骤。
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(pythonpath) + (os.pathsep + existing if existing else "")
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=False, env=env, timeout=timeout)


def _stage_copy(
    manifest: PackageManifest,
    source: Any,
    *,
    server_dir: Path,
    client_dir: Path | None,
    backend_dest: Path,
    frontend: tuple[Path, str] | None,
    steps: list[dict[str, Any]],
    dependencies: DependencyPlan | None = None,
) -> tuple[dict[str, Any] | None, CliResult | None]:
    config_path = find_config(server_dir)
    try:
        config_original = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, _failure(manifest.id, [_problem("XADM-PKG-001", f"读取配置文件失败：{exc}", package=manifest.id)])
    frontend_dir, extension = frontend if frontend is not None else (None, "")
    frontend_rel = f"src/extensions/{extension}" if extension else ""
    frontend_dest = (client_dir / frontend_rel) if extension and client_dir is not None else None
    dependency_summary = _dependency_summary(dependencies)
    state: dict[str, Any] = {
        "config_path": config_path,
        "config_original": config_original,
        "config_changes": {},
        "backend_backup": None,
        "frontend_backup": None,
        "frontend_dest": frontend_dest,
        "frontend_rel": frontend_rel,
        "module_ids": [module.id for module in manifest.modules],
        **dependency_summary,
    }
    try:
        package_changes: list[dict[str, Any]] = []
        if dependencies is not None:
            for package_id in dependencies.packages_to_enable:
                package_changes.append(enable_official_package(config_path, package_id))
        state["config_changes"]["dependency_packages"] = package_changes
        if manifest.kind == "official":
            state["config_changes"]["package_disable"] = enable_official_package(config_path, manifest.id)
        dependency_modules = list(dependencies.modules_to_enable) if dependencies is not None else []
        state["config_changes"]["dependency_modules"] = enable_modules(config_path, dependency_modules)
        state["config_changes"]["modules"] = enable_modules(config_path, state["module_ids"])
        detail = f"已更新 {config_path.name} 模块/包启用配置"
        if dependency_modules or package_changes:
            detail += (
                f"（依赖模块：{', '.join(dependency_modules) or '无'}；"
                f"依赖包：{', '.join(dependencies.packages_to_enable) if dependencies else '无'}）"
            )
        steps.append({"step": "config", "status": "done", "detail": detail})
        if dependencies is not None and (dependencies.dependency_modules or dependency_modules or package_changes):
            steps.append(
                {
                    "step": "dependencies",
                    "status": "done",
                    "detail": (
                        f"依赖模块：{', '.join(dependencies.dependency_modules) or '无'}；"
                        f"依赖包：{', '.join(dependencies.packages_to_enable) or '无'}"
                    ),
                }
            )
        state["backend_backup"] = install_directory(
            source.root,
            backend_dest,
            server_dir=server_dir,
            backup_name=f"backend-{manifest.id}",
        )
        steps.append({"step": "copy_backend", "status": "done", "detail": str(backend_dest)})
        if frontend is not None and client_dir is not None and frontend_dest is not None:
            state["frontend_backup"] = install_directory(
                frontend[0],
                frontend_dest,
                server_dir=server_dir,
                backup_name=f"frontend-{manifest.id}",
            )
            steps.append({"step": "copy_frontend", "status": "done", "detail": str(frontend_dest)})
    except (PluginConfigError, PluginLedgerError, OSError) as exc:
        _rollback_install(
            server_dir=server_dir,
            backend_dest=backend_dest,
            backend_backup=state["backend_backup"],
            frontend_dest=frontend_dest,
            frontend_backup=state["frontend_backup"],
            config_path=config_path,
            config_original=config_original,
        )
        return None, _failure(manifest.id, [_problem("XADM-PKG-001", str(exc), package=manifest.id)])
    return state, None


def _run_backend_step(
    manifest: PackageManifest,
    server_dir: Path,
    backend_dest: Path,
    options: dict[str, Any],
) -> tuple[dict[str, Any], list[Problem] | None]:
    cmd = _backend_install_command(server_dir, backend_dest, manifest, options)
    try:
        child = _run_subprocess(cmd, cwd=server_dir, pythonpath=backend_dest)
        payload = _parse_child_payload(child.stdout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        failed = {"ok": False, "error": f"执行后端安装命令失败：{exc}"}
        return failed, _error_from_child(failed, manifest)
    if child.returncode != 0 or payload.get("ok") is False:
        diagnostics = _child_diagnostics(child)
        payload = {**payload, **diagnostics, "ok": False}
        if not str(payload.get("error") or "").strip():
            detail = diagnostics["stderr_tail"] or diagnostics["stdout_tail"] or f"退出码 {child.returncode}"
            payload["error"] = f"后端安装命令失败（退出码 {child.returncode}）：{detail}"
        # 若子进程结构化载荷带 problems，仍以结构化问题为主；错误消息附加 stderr 便于排障
        problems = _error_from_child(payload, manifest)
        return payload, problems
    return payload, None


def _finalize_success(
    *,
    manifest: PackageManifest,
    source: Any,
    state: dict[str, Any],
    server_dir: Path,
    backend_dest: Path,
    backend_rel: str,
    child_payload: dict[str, Any],
    steps: list[dict[str, Any]],
    options: dict[str, Any],
    ledger: dict[str, Any],
    json_output: bool,
) -> CliResult:
    frontend_dest: Path | None = state["frontend_dest"]
    record: dict[str, Any] = {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "kind": manifest.kind,
        "source": source.source,
        "installed_at": utc_now_iso(),
        "backend_path": backend_rel,
        "frontend_path": state["frontend_rel"],
        "manifest_relative": (Path(manifest.root) / "xadmin.json").relative_to(source.root).as_posix(),
        "apps": list(manifest.backend.apps),
        "modules": state["module_ids"],
        "dependency_modules": state.get("dependency_modules", []),
        "required_modules": state.get("required_modules", state["module_ids"]),
        "required_packages": state.get("required_packages", []),
        "dependency_packages": state.get("dependency_packages", []),
        "missing_packages": state.get("missing_packages", []),
        "backend_files": hash_tree(backend_dest),
        "frontend_files": hash_tree(frontend_dest) if frontend_dest is not None else {},
    }
    ledger["plugins"][manifest.id] = record
    save_ledger(server_dir, ledger)
    steps.append({"step": "ledger", "status": "done", "detail": str(server_dir / "plugins" / ".xadmin-plugins.json")})
    restart_result: dict[str, Any] | None = None
    problems_out: list[Problem] = []
    if options.get("restart"):
        cmd_restart, _text = _restart_spec()
        restart_result = run_restart(cmd_restart, server_dir)
        steps.append(
            {
                "step": "restart",
                "status": "done" if restart_result.get("ok") else "failed",
                "detail": " ".join(cmd_restart),
            }
        )
        if not restart_result.get("ok"):
            problems_out.append(_problem("XADM-PKG-001", "重启命令执行失败", package=manifest.id))
    ok = not problems_out
    payload = {
        "ok": ok,
        "package_id": manifest.id,
        "version": manifest.version,
        "kind": manifest.kind,
        "backend_path": backend_rel,
        "frontend_path": state["frontend_rel"],
        "modules": state["module_ids"],
        "dependency_modules": state.get("dependency_modules", []),
        "required_modules": state.get("required_modules", state["module_ids"]),
        "required_packages": state.get("required_packages", []),
        "dependency_packages": state.get("dependency_packages", []),
        "missing_packages": state.get("missing_packages", []),
        "apps": list(manifest.backend.apps),
        "steps": steps,
        "backend_result": child_payload,
        "config_changes": state["config_changes"],
        "restart": restart_result,
        "restart_hint": restart_hint(),
        "problems": [problem_to_dict(item) for item in problems_out],
    }
    result = CliResult(payload=payload, exit_code=0 if ok else 1)
    result.error_lines.extend(problems_to_error_lines(problems_out))
    if not json_output:
        result.lines.append(f"[xadmin plugin install] {manifest.id} {manifest.version} 安装完成")
        result.lines.append(f"  后端：{backend_dest}")
        if frontend_dest is not None:
            result.lines.append(f"  前端：{frontend_dest}")
        result.lines.append(f"  模块：{', '.join(state['module_ids']) or '无'}")
        if not restart_result:
            result.lines.append(f"  重启提示：{restart_hint()}")
    return result


def _dependency_failure(
    manifest: PackageManifest,
    dependencies: DependencyPlan,
    *,
    steps: list[dict[str, Any]],
) -> CliResult:
    steps.append(
        {
            "step": "dependencies",
            "status": "failed",
            "detail": dependencies.problems[0].message,
        }
    )
    return _failure(
        manifest.id,
        list(dependencies.problems),
        steps=steps,
        extra=_dependency_summary(dependencies),
    )


def run_plugin_install(options: dict[str, Any]) -> CliResult:
    """``xadmin plugin install <target>`` 主流程。"""

    target = str(options.get("target") or "").strip()
    if not target:
        return _failure("", [_problem("XADM-PKG-001", "缺少插件来源参数 target")])
    steps: list[dict[str, Any]] = []
    source_cm = None
    try:
        server_dir = resolve_server_dir(options)
        source_cm = resolve_source(target, ref=str(options.get("ref") or ""))
        source = source_cm.__enter__()
        manifest = _load_and_validate(source.root, server_dir)
        frontend = _frontend_info(source.root, manifest)
        client_dir = resolve_client_dir(options, server_dir, required=frontend is not None)
        backend_rel, backend_dest = _backend_destination(server_dir, manifest, source.root)
        config_path = find_config(server_dir)
        dependencies = resolve_plugin_dependencies(
            manifest,
            server_dir=server_dir,
            config_path=config_path,
            source_root=source.root,
        )
        if dependencies.problems and not options.get("dry_run"):
            return _dependency_failure(manifest, dependencies, steps=steps)
        if options.get("dry_run"):
            return _dry_run_result(
                manifest=manifest,
                source=source,
                server_dir=server_dir,
                client_dir=client_dir,
                backend_rel=backend_rel,
                backend_dest=backend_dest,
                frontend=frontend,
                dependencies=dependencies,
            )
        ledger = load_ledger(server_dir)
        conflict = _conflict_failure(
            manifest,
            ledger,
            server_dir=server_dir,
            client_dir=client_dir,
            backend_dest=backend_dest,
            force=bool(options.get("force")),
        )
        if conflict is not None:
            return conflict
        state, stage_failure = _stage_copy(
            manifest,
            source,
            server_dir=server_dir,
            client_dir=client_dir,
            backend_dest=backend_dest,
            frontend=frontend,
            steps=steps,
            dependencies=dependencies,
        )
        if stage_failure is not None or state is None:
            return stage_failure or _failure(manifest.id, [_problem("XADM-PKG-001", "插件文件复制失败")])
        child_payload, backend_problems = _run_backend_step(manifest, server_dir, backend_dest, options)
        if backend_problems is not None:
            _rollback_install(
                server_dir=server_dir,
                backend_dest=backend_dest,
                backend_backup=state["backend_backup"],
                frontend_dest=state["frontend_dest"],
                frontend_backup=state["frontend_backup"],
                config_path=state["config_path"],
                config_original=state["config_original"],
            )
            steps.append({"step": "backend", "status": "failed", "detail": backend_problems[0].message})
            return _failure(manifest.id, backend_problems, steps=steps, extra={"backend_result": child_payload})
        steps.append({"step": "backend", "status": "done", "detail": "package install 完成"})
        return _finalize_success(
            manifest=manifest,
            source=source,
            state=state,
            server_dir=server_dir,
            backend_dest=backend_dest,
            backend_rel=backend_rel,
            child_payload=child_payload,
            steps=steps,
            options=options,
            ledger=ledger,
            json_output=bool(options.get("json_output")),
        )
    except (PluginCommandError, PluginConfigError, PluginLedgerError, PluginSourceError) as exc:
        code = getattr(exc, "code", "XADM-PKG-001")
        return _failure("", [_problem(code, str(exc))], steps=steps)
    finally:
        if source_cm is not None:
            source_cm.__exit__(None, None, None)


__all__ = ["run_plugin_install", "run_restart"]
