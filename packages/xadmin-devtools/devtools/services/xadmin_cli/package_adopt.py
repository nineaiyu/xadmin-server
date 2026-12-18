#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin package adopt``：从 Django app 目录派生 v2 ``xadmin.json`` 草案（只读、无数据库）。"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.apps import apps as django_apps
from django.core.exceptions import AppRegistryNotReady, ImproperlyConfigured
from packaging.version import InvalidVersion, Version

from common.core.package import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    BackendDeclaration,
    ContractsDeclaration,
    DataDeclaration,
    FrontendDeclaration,
    PackageManifest,
    Problem,
    host_version,
    manifest_to_dict,
    validate_package_manifest,
)
from common.plugin_sdk import PLUGIN_SDK_VERSION
from devtools.services.plugins.package_scaffold import FRONTEND_SDK_VERSION, sdk_backend_range
from devtools.services.plugins.request import DEFAULT_HOST

from .output import CliResult, problem_to_dict, problems_to_error_lines

_EXTENSION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")


# ---------------------------------------------------------------- 共享辅助


def default_host_range() -> str:
    """宿主兼容区间：按当前宿主版本取 ``>=主.次,<下一主版本``，不可用时回落模板默认值。"""

    raw = host_version().strip()
    if not raw:
        return DEFAULT_HOST
    try:
        release = Version(raw).release
    except InvalidVersion:
        return DEFAULT_HOST
    if not release:
        return DEFAULT_HOST
    major = release[0]
    if len(release) >= 2:
        return f">={major}.{release[1]},<{major + 1}"
    return f">={major},<{major + 1}"


def default_sdk_ranges() -> tuple[str, str]:
    """默认 SDK 兼容区间（后端按 ``PLUGIN_SDK_VERSION`` 构造，前端对齐模板 `^1`）。"""

    return sdk_backend_range(), f"^{FRONTEND_SDK_VERSION}"


def write_manifest_output(output: Path, data: dict[str, Any], package_id: str, *, force: bool) -> Problem | None:
    """写出清单文件；已存在需 ``--force``，不自动创建父目录，失败转结构化 Problem。"""

    if output.exists() and not force:
        return Problem(
            code="XADM-PKG-409",
            message=f"输出路径已存在：{output}（确认覆盖请加 --force）",
            package=package_id,
            path=str(output),
        )
    if not output.parent.is_dir():
        return Problem(
            code="XADM-PKG-001",
            message=f"输出目录不存在：{output.parent}",
            package=package_id,
            path=str(output),
        )
    try:
        content = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        output.write_text(content, encoding="utf-8")
    except OSError as exc:
        return Problem(code="XADM-PKG-001", message=f"写入清单失败：{exc}", package=package_id, path=str(output))
    return None


# ---------------------------------------------------------------- 目标解析


@dataclass(frozen=True)
class TargetInfo:
    """adopt 目标：app 目录 + 归一后的 app label / 显示名 + 生成告警。"""

    app_dir: Path
    label: str
    verbose_name: str
    warnings: tuple[str, ...] = ()


def _string_constant(node: ast.AST) -> str | None:
    """取字符串字面量（兼容 ``_("...")`` / gettext 包裹）。"""

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call) and node.args:
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    return None


def _parse_apps_py(app_dir: Path) -> tuple[str, str]:
    """静态解析 ``apps.py`` 中的 AppConfig ``name`` 与 ``verbose_name``（不导入模块）。"""

    path = app_dir / "apps.py"
    if not path.is_file():
        return "", ""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return "", ""
    name = ""
    verbose_name = ""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if not isinstance(target, ast.Name):
                    continue
                value = _string_constant(stmt.value)
                if value is None:
                    continue
                if target.id == "name" and not name:
                    name = value.strip()
                elif target.id == "verbose_name" and not verbose_name:
                    verbose_name = value.strip()
    return name, verbose_name


def _lookup_app_config(target: str) -> Any | None:
    """按 app label 取 Django AppConfig；未配置 Django 或未安装时返回 None。"""

    try:
        return django_apps.get_app_config(target)
    except (LookupError, AppRegistryNotReady, ImproperlyConfigured):
        return None


def _target_from_dir(app_dir: Path, config: Any | None = None) -> TargetInfo:
    warnings: list[str] = []
    parsed_name, parsed_verbose = _parse_apps_py(app_dir)
    if not (app_dir / "apps.py").is_file():
        warnings.append("未找到 apps.py：name 与 app label 由目录名推断")
    elif not parsed_name and config is None:
        warnings.append("apps.py 未解析到 AppConfig.name：app label 使用目录名回落")
    if not (app_dir / "models.py").is_file():
        warnings.append("未找到 models.py：按无模型包生成草案")
    if config is not None:
        raw_label = str(getattr(config, "label", "") or getattr(config, "name", "") or app_dir.name)
        verbose_name = str(getattr(config, "verbose_name", "") or parsed_verbose)
    else:
        raw_label = parsed_name.rsplit(".", 1)[-1] if parsed_name else app_dir.name
        verbose_name = parsed_verbose
    label = raw_label.strip().lower().replace("-", "_")
    return TargetInfo(app_dir=app_dir, label=label, verbose_name=verbose_name.strip(), warnings=tuple(warnings))


def _resolve_target(raw: str) -> TargetInfo | None:
    """目标解析顺序：已存在目录路径 → 已安装 Django app label。"""

    candidate = Path(raw).expanduser()
    if candidate.is_dir():
        return _target_from_dir(candidate.resolve())
    config = _lookup_app_config(raw)
    if config is not None:
        directory = Path(str(getattr(config, "path", "") or "")).expanduser()
        if directory.is_dir():
            return _target_from_dir(directory.resolve(), config)
    return None


# ---------------------------------------------------------------- 清单生成


def _safe_extension_name(value: str) -> bool:
    return bool(value) and ".." not in value and _EXTENSION_NAME_PATTERN.match(value) is not None


def _detect_extensions(app_dir: Path, package_id: str, label: str) -> str:
    """探测 ``src/extensions/<id>``（当前目录或父目录），命中则回填相对扩展名。"""

    candidates: list[str] = []
    for value in (package_id, package_id.replace("_", "-"), label, label.replace("_", "-")):
        cleaned = value.strip()
        if cleaned and cleaned not in candidates and _safe_extension_name(cleaned):
            candidates.append(cleaned)
    for root in (app_dir / "src" / "extensions", app_dir.parent / "src" / "extensions"):
        for name in candidates:
            if (root / name).is_dir():
                return name
    return ""


def _build_manifest(info: TargetInfo, options: dict[str, Any]) -> PackageManifest:
    raw_id = str(options.get("package_id") or info.label).strip()
    package_id = raw_id.lower().replace("-", "_")
    package_name = str(options.get("name") or "").strip() or info.verbose_name or package_id
    version = str(options.get("version") or "").strip() or "1.0.0"
    host = default_host_range()
    sdk_backend, sdk_frontend = default_sdk_ranges()
    extensions = _detect_extensions(info.app_dir, package_id, info.label)
    seeds = ("seeds",) if (info.app_dir / "seeds").is_dir() else ()
    return PackageManifest(
        id=package_id,
        name=package_name,
        version=version,
        schema_version=MANIFEST_SCHEMA_VERSION,
        kind="third-party",
        description="",
        host=host,
        sdk_backend=sdk_backend,
        sdk_frontend=sdk_frontend,
        requires=(),
        contracts=ContractsDeclaration(),
        modules=(),
        backend=BackendDeclaration(apps=(info.label,)),
        frontend=FrontendDeclaration(package="", mode="bundled", i18n="", contributions="", extensions=extensions),
        seeds=seeds,
        data=DataDeclaration(),
        permissions=(),
        root=info.app_dir,
    )


# ---------------------------------------------------------------- 输出与结果


def _warning_lines(warnings: list[str]) -> list[str]:
    return [f"[warning] {item}" for item in warnings]


def _failure_result(
    target: str,
    manifest: PackageManifest | None,
    output_path: Path | None,
    problems: list[Problem],
    warnings: list[str],
) -> CliResult:
    payload: dict[str, Any] = {
        "ok": False,
        "action": "adopt",
        "target": target,
        "package_id": manifest.id if manifest is not None else "",
        "output": str(output_path) if output_path is not None else None,
        "written": None,
        "files": [],
        "manifest": manifest_to_dict(manifest) if manifest is not None else None,
        "warnings": warnings,
        "problems": [problem_to_dict(problem) for problem in problems],
    }
    error_lines = _warning_lines(warnings) + problems_to_error_lines(problems)
    return CliResult(payload=payload, error_lines=error_lines, exit_code=1)


def _human_lines(
    target: str,
    info: TargetInfo,
    manifest: PackageManifest,
    manifest_data: dict[str, Any],
    written: str | None,
) -> list[str]:
    lines = [
        f"[xadmin package adopt] {target} → {manifest.id}",
        f"  目录：{info.app_dir}",
        f"  名称：{manifest.name}",
        f"  版本：{manifest.version}",
        f"  宿主约束：{manifest.host}",
        f"  SDK：backend={manifest.sdk_backend}，frontend={manifest.sdk_frontend}",
        f"  APPS：{','.join(manifest.backend.apps) or '-'}",
        f"  seeds：{','.join(manifest.seeds) or '-'}",
        f"  前端扩展：{manifest.frontend.extensions or '-'}",
        "清单草案（xadmin.json，schemaVersion 2）：",
        json.dumps(manifest_data, ensure_ascii=False, indent=2, sort_keys=True),
    ]
    if written:
        lines.append(f"已写入：{written}")
        lines.append(f"下一步：python manage.py xadmin package validate {written} --deep")
    else:
        lines.append("预览模式（未写盘）；确认后加 --output <路径> 写入，再用 --deep 校验：")
        lines.append(f"  python manage.py xadmin package validate {info.app_dir / MANIFEST_FILENAME} --deep")
    return lines


def run_adopt(options: dict[str, Any]) -> CliResult:
    """``xadmin package adopt <target>``：预览 / 写出 v2 ``xadmin.json`` 草案。"""

    target = str(options.get("target") or "").strip()
    json_output = bool(options.get("json_output"))
    output_raw = str(options.get("output") or "").strip()
    output_path = Path(output_raw).expanduser().resolve() if output_raw else None
    if not target:
        problem = Problem(code="XADM-PKG-301", message="adopt 目标不能为空")
        return _failure_result(target, None, output_path, [problem], [])
    info = _resolve_target(target)
    if info is None:
        problem = Problem(code="XADM-PKG-301", message=f"未找到 Django app 或目录：{target}", package=target)
        return _failure_result(target, None, output_path, [problem], [])
    manifest = _build_manifest(info, options)
    manifest_data = manifest_to_dict(manifest)
    warnings = list(info.warnings)
    problems = validate_package_manifest(
        manifest,
        host_version=host_version(),
        sdk_backend_version=PLUGIN_SDK_VERSION,
    )
    if problems:
        return _failure_result(target, manifest, output_path, problems, warnings)
    existing = info.app_dir / MANIFEST_FILENAME
    if existing.is_file() and not options.get("force"):
        problem = Problem(
            code="XADM-PKG-409",
            message=f"{info.app_dir} 已存在 {MANIFEST_FILENAME}（v2 清单，无需 adopt；确需生成草案请加 --force）",
            package=manifest.id,
            path=str(existing),
        )
        return _failure_result(target, manifest, output_path, [problem], warnings)
    written: str | None = None
    if output_path is not None:
        write_problem = write_manifest_output(
            output_path,
            manifest_data,
            manifest.id,
            force=bool(options.get("force")),
        )
        if write_problem is not None:
            return _failure_result(target, manifest, output_path, [write_problem], warnings)
        written = str(output_path)
    payload: dict[str, Any] = {
        "ok": True,
        "action": "adopt",
        "target": target,
        "package_id": manifest.id,
        "output": str(output_path) if output_path is not None else None,
        "written": written,
        "files": [written] if written else [],
        "manifest": manifest_data,
        "warnings": warnings,
        "problems": [],
    }
    result = CliResult(payload=payload, error_lines=_warning_lines(warnings))
    if not json_output:
        result.lines.extend(_human_lines(target, info, manifest, manifest_data, written))
    return result
