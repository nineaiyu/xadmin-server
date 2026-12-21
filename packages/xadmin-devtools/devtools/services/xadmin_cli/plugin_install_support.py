#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""源码插件安装辅助：清单校验、目标路径、计划载荷、子进程重启与回滚（从 ``plugin_install`` 拆出）."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from common.core.package import (
    PackageManifest,
    PackageManifestError,
    Problem,
    load_package_manifest,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION

from .output import CliResult, problem_to_dict, problems_to_error_lines
from .package_install_notice import restart_hint
from .plugin_dependencies import DependencyPlan
from .plugin_ledger import changed_files, move_to_backup, restore_backup
from .plugin_paths import PluginCommandError, host_version
from .plugin_source import read_pyproject_name


def _problem(code: str, message: str, *, package: str = "", path: str = "") -> Problem:
    return Problem(code=code, message=message, package=package, path=path)


def _failure(
    package_id: str,
    problems: list[Problem],
    *,
    steps: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> CliResult:
    payload: dict[str, Any] = {
        "ok": False,
        "package_id": package_id,
        "problems": [problem_to_dict(item) for item in problems],
        "error": problems[0].message if problems else "插件安装失败",
        "steps": steps or [],
    }
    if extra:
        payload.update(extra)
    result = CliResult(payload=payload, exit_code=1)
    result.error_lines.extend(problems_to_error_lines(problems))
    return result


def _load_and_validate(source_root: Path, server_dir: Path) -> PackageManifest:
    try:
        manifest = load_package_manifest(source_root)
    except PackageManifestError as exc:
        raise PluginCommandError(f"[{exc.code}] {exc}", code=exc.code) from exc
    problems = validate_package_manifest(
        manifest,
        host_version=host_version(server_dir),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    errors = [item for item in problems if item.severity != "warning"]
    if errors:
        first = errors[0]
        raise PluginCommandError(f"[{first.code}] {first.message}", code=first.code)
    return manifest


def _frontend_info(source_root: Path, manifest: PackageManifest) -> tuple[Path, str] | None:
    """bundled 源码插件：包根 ``frontend/`` → client ``src/extensions/<ext>``。"""

    if manifest.frontend.mode != "bundled":
        return None
    frontend = source_root / "frontend"
    if not frontend.is_dir():
        return None
    extension = manifest.frontend.extensions.strip() or manifest.id
    return frontend, extension


def _backend_destination(server_dir: Path, manifest: PackageManifest, source_root: Path) -> tuple[str, Path]:
    """第三方插件 → ``plugins/<id>``；官方包 → ``packages/<pyproject-name>``。"""

    if manifest.kind == "official":
        dist_name = read_pyproject_name(source_root) or f"xadmin-{manifest.id.replace('_', '-')}"
        relative = Path("packages") / dist_name
    else:
        relative = Path("plugins") / manifest.id
    return relative.as_posix(), server_dir / relative


def _is_manifest_stub(root: Path) -> bool:
    """最小核心导出的官方包存根目录（仅含 xadmin.json，无源码）。"""

    if not root.is_dir():
        return False
    files = [path for path in root.rglob("*") if path.is_file()]
    return len(files) == 1 and files[0].name == "xadmin.json"


def _modified_existing(record: dict[str, Any], server_dir: Path, client_dir: Path | None) -> list[str]:
    """已安装记录相对当前磁盘的本地修改列表（backend + frontend）。"""

    changed: list[str] = []
    backend_rel = str(record.get("backend_path") or "")
    if backend_rel:
        backend_dir = server_dir / backend_rel
        changed.extend(f"backend:{item}" for item in changed_files(backend_dir, record.get("backend_files") or {}))
    frontend_rel = str(record.get("frontend_path") or "")
    if frontend_rel and client_dir is not None:
        frontend_dir = client_dir / frontend_rel
        changed.extend(f"frontend:{item}" for item in changed_files(frontend_dir, record.get("frontend_files") or {}))
    return changed


def _dependency_summary(dependencies: DependencyPlan | None) -> dict[str, Any]:
    if dependencies is None:
        return {
            "required_modules": [],
            "dependency_modules": [],
            "required_packages": [],
            "dependency_packages": [],
            "missing_modules": [],
            "missing_packages": [],
        }
    return {
        "required_modules": list(dependencies.required_modules),
        "dependency_modules": list(dependencies.dependency_modules),
        "required_packages": list(dependencies.required_packages),
        "dependency_packages": list(dependencies.packages_to_enable),
        "missing_modules": list(dependencies.missing_modules),
        "missing_packages": list(dependencies.missing_packages),
    }


def _dependency_step_detail(dependencies: DependencyPlan) -> str:
    parts = [
        f"依赖模块：{', '.join(dependencies.dependency_modules) or '无'}",
        f"需启用包：{', '.join(dependencies.packages_to_enable) or '无'}",
    ]
    if dependencies.missing_packages:
        parts.append(f"缺失包：{', '.join(dependencies.missing_packages)}")
    return "；".join(parts)


def _plan_payload(
    *,
    manifest: PackageManifest,
    source_info: dict[str, Any],
    source_root: Path,
    server_dir: Path,
    client_dir: Path | None,
    backend_rel: str,
    backend_dest: Path,
    frontend: tuple[Path, str] | None,
    dependencies: DependencyPlan | None = None,
) -> dict[str, Any]:
    own_modules = [module.id for module in manifest.modules]
    summary = _dependency_summary(dependencies)
    plan: dict[str, Any] = {
        "package_id": manifest.id,
        "version": manifest.version,
        "kind": manifest.kind,
        "source": source_info,
        "backend": {
            "source": str(source_root),
            "destination": str(backend_dest),
            "relative": backend_rel,
        },
        "frontend": None,
        "modules": own_modules,
        "apps": list(manifest.backend.apps),
        "dry_run": True,
        "required_modules": summary["required_modules"] or own_modules,
        "dependency_modules": summary["dependency_modules"],
        "required_packages": summary["required_packages"],
        "dependency_packages": summary["dependency_packages"],
        "missing_modules": summary["missing_modules"],
        "missing_packages": summary["missing_packages"],
    }
    if frontend is not None and client_dir is not None:
        frontend_dir, extension = frontend
        plan["frontend"] = {
            "source": str(frontend_dir),
            "destination": str(client_dir / "src" / "extensions" / extension),
            "relative": f"src/extensions/{extension}",
        }
    return plan


def _backend_install_command(
    server_dir: Path,
    dest: Path,
    manifest: PackageManifest,
    options: dict[str, Any],
) -> list[str]:
    cmd = [sys.executable, str(server_dir / "manage.py"), "xadmin", "package", "install", str(dest), "--json"]
    if manifest.kind == "official" or options.get("no_enable"):
        cmd.append("--no-enable")
    if options.get("skip_migrate"):
        cmd.append("--skip-migrate")
    if options.get("skip_seeds"):
        cmd.append("--skip-seeds")
    return cmd


def _parse_child_payload(stdout: str) -> dict[str, Any]:
    text = str(stdout or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            return {}
        try:
            data = json.loads(text[start : end + 1])
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


def _tail_text(value: str, limit: int = 4000) -> str:
    text = str(value or "").strip()
    return text[-limit:]


def _child_diagnostics(child: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """子进程失败诊断信息（JSON 载荷 + 人类输出统一保留，避免只剩泛化报错）。"""
    return {
        "exit_code": child.returncode,
        "stdout_tail": _tail_text(child.stdout),
        "stderr_tail": _tail_text(child.stderr),
    }


def _restart_spec() -> tuple[list[str], str]:
    raw = str(os.environ.get("XADMIN_PLUGIN_RESTART_CMD", "") or "").strip()
    if raw:
        return shlex.split(raw), raw
    cmd = ["docker", "restart", "xadmin-server", "xadmin-celery-worker", "xadmin-celery-heavy"]
    return cmd, " ".join(cmd)


def run_restart(cmd: list[str], server_dir: Path) -> dict[str, Any]:
    try:
        result = subprocess.run(cmd, cwd=str(server_dir), capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "command": cmd, "error": str(exc)}
    return {
        "ok": result.returncode == 0,
        "command": cmd,
        "exit_code": result.returncode,
        "stdout": (result.stdout or "")[-2000:],
        "stderr": (result.stderr or "")[-2000:],
    }


def _rollback_install(
    *,
    server_dir: Path,
    backend_dest: Path,
    backend_backup: Path | None,
    frontend_dest: Path | None,
    frontend_backup: Path | None,
    config_path: Path,
    config_original: str | None,
) -> None:
    if backend_backup is not None:
        restore_backup(backend_backup, backend_dest)
    elif backend_dest.exists():
        move_to_backup(backend_dest, server_dir=server_dir, name=f"rollback-{backend_dest.name}")
    if frontend_dest is not None:
        if frontend_backup is not None:
            restore_backup(frontend_backup, frontend_dest)
        elif frontend_dest.exists():
            move_to_backup(frontend_dest, server_dir=server_dir, name=f"rollback-{frontend_dest.name}")
    if config_original is not None:
        try:
            config_path.write_text(config_original, encoding="utf-8")
        except OSError:
            pass


def _error_from_child(payload: dict[str, Any], manifest: PackageManifest) -> list[Problem]:
    problems: list[Problem] = []
    raw_problems = payload.get("problems")
    if isinstance(raw_problems, list):
        for item in raw_problems:
            if isinstance(item, dict) and item.get("code"):
                problems.append(
                    Problem(
                        code=str(item.get("code") or "XADM-PKG-001"),
                        message=str(item.get("message") or "后端安装失败"),
                        package=str(item.get("package") or manifest.id),
                        path=str(item.get("path") or ""),
                    )
                )
    if problems:
        return problems
    error = str(payload.get("error") or "").strip()
    match = re.search(r"XADM-PKG-\d+", error)
    code = match.group(0) if match else "XADM-PKG-001"
    return [_problem(code, error or "后端安装命令失败", package=manifest.id)]


def _dry_run_result(
    *,
    manifest: PackageManifest,
    source: Any,
    server_dir: Path,
    client_dir: Path | None,
    backend_rel: str,
    backend_dest: Path,
    frontend: tuple[Path, str] | None,
    dependencies: DependencyPlan | None = None,
) -> CliResult:
    plan = _plan_payload(
        manifest=manifest,
        source_info=source.source,
        source_root=source.root,
        server_dir=server_dir,
        client_dir=client_dir,
        backend_rel=backend_rel,
        backend_dest=backend_dest,
        frontend=frontend,
        dependencies=dependencies,
    )
    problems = list(dependencies.problems) if dependencies is not None else []
    summary = _dependency_summary(dependencies)
    steps: list[dict[str, Any]] = [{"step": "plan", "status": "preview", "detail": "预览模式，未写文件/未执行安装"}]
    if dependencies is not None and (
        dependencies.dependency_modules or dependencies.packages_to_enable or dependencies.problems
    ):
        steps.append(
            {
                "step": "dependencies",
                "status": "failed" if dependencies.problems else "preview",
                "detail": _dependency_step_detail(dependencies),
            }
        )
    payload = {
        "ok": not problems,
        "dry_run": True,
        "package_id": manifest.id,
        "version": manifest.version,
        "kind": manifest.kind,
        "plan": plan,
        "modules": [module.id for module in manifest.modules],
        **summary,
        "steps": steps,
        "restart_hint": restart_hint(),
        "problems": [problem_to_dict(item) for item in problems],
    }
    if problems:
        payload["error"] = problems[0].message
    result = CliResult(payload=payload, exit_code=1 if problems else 0)
    if problems:
        result.error_lines.extend(problems_to_error_lines(problems))
    result.lines.extend(
        [
            f"[xadmin plugin install] {manifest.id} {manifest.version}（{manifest.kind}）",
            f"  后端：{source.root} → {backend_dest}",
            f"  前端：{(client_dir / 'src' / 'extensions' / frontend[1]) if frontend and client_dir else '无'}",
            f"  模块：{', '.join(module.id for module in manifest.modules) or '无'}",
            f"  依赖模块：{', '.join(summary['dependency_modules']) or '无'}",
            "预览模式（--dry-run，未写盘）；去掉 --dry-run 执行安装。",
        ]
    )
    return result


def _conflict_failure(
    manifest: PackageManifest,
    ledger: dict[str, Any],
    *,
    server_dir: Path,
    client_dir: Path | None,
    backend_dest: Path,
    force: bool,
) -> CliResult | None:
    existing = ledger["plugins"].get(manifest.id)
    if isinstance(existing, dict):
        modified = _modified_existing(existing, server_dir, client_dir)
        if modified and not force:
            message = f"插件 {manifest.id} 已安装且检测到本地修改（{', '.join(modified[:5])}）；如需覆盖请加 --force"
            return _failure(manifest.id, [_problem("XADM-PKG-409", message, package=manifest.id)])
        return None
    if backend_dest.exists() and not force and not (manifest.kind == "official" and _is_manifest_stub(backend_dest)):
        message = f"目标目录已存在且不在安装台账中：{backend_dest}；如需覆盖请加 --force"
        return _failure(manifest.id, [_problem("XADM-PKG-409", message, package=manifest.id, path=str(backend_dest))])
    return None
