#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``.xadminpkg`` SBOM 依赖清单采集与可选漏洞扫描.

- 依赖清单优先解析锁文件（``uv.lock`` / ``pnpm-lock.yaml`` / ``package-lock.json``），
  解析成功产出含 ``version`` / ``resolved: true`` 的真实依赖条目；无锁文件时回退
  ``pyproject.toml`` / ``package.json`` 声明依赖（``resolved: false``）。
- 漏洞扫描默认跳过：环境变量 ``XADMIN_PACKAGE_AUDIT`` 为真值时调用可用的
  ``pip-audit`` / ``npm audit``，解析失败或超时按 ``skipped`` 记录不崩溃。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import yaml

_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_NPM_DEPENDENCY_SECTIONS = ("dependencies", "peerDependencies", "optionalDependencies")
#: 漏洞扫描开关与严格阻断开关（真值语义与仓库其他布尔环境变量一致）
AUDIT_ENV = "XADMIN_PACKAGE_AUDIT"
AUDIT_STRICT_ENV = "XADMIN_PACKAGE_AUDIT_STRICT"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_AUDIT_TIMEOUT = 60


def _dep_entry(
    ecosystem: str,
    name: str,
    requirement: str,
    source: str,
    *,
    version: str = "",
    resolved: bool = False,
) -> dict[str, Any]:
    return {
        "ecosystem": ecosystem,
        "name": name,
        "version": version,
        "requirement": requirement,
        "source": source,
        "resolved": resolved,
    }


def _python_dependency_entries(root: Path) -> list[dict[str, Any]]:
    """读取 ``pyproject.toml`` 的 ``project`` 依赖声明，解析失败按无依赖处理。"""

    path = root / "pyproject.toml"
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return []
    project = data.get("project") if isinstance(data, dict) else None
    if not isinstance(project, dict):
        return []
    raw_groups: list[object] = []
    dependencies = project.get("dependencies")
    if isinstance(dependencies, list):
        raw_groups.append(dependencies)
    optional = project.get("optional-dependencies")
    if isinstance(optional, dict):
        raw_groups.extend(optional[key] for key in sorted(optional) if isinstance(optional[key], list))
    entries: list[dict[str, Any]] = []
    for group in raw_groups:
        if not isinstance(group, list):
            continue
        for item in group:
            if not isinstance(item, str) or not item.strip():
                continue
            requirement = item.strip()
            match = _REQUIREMENT_NAME.match(requirement)
            name = match.group(1) if match else requirement
            entries.append(_dep_entry("python", name, requirement, "pyproject.toml"))
    return entries


def _npm_dependency_entries(root: Path) -> list[dict[str, Any]]:
    """读取 ``package.json`` 的依赖声明，解析失败按无依赖处理。"""

    path = root / "package.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    entries: list[dict[str, Any]] = []
    for section in _NPM_DEPENDENCY_SECTIONS:
        mapping = data.get(section)
        if not isinstance(mapping, dict):
            continue
        for name in sorted(mapping):
            version = mapping[name]
            if isinstance(name, str) and name and isinstance(version, str):
                entries.append(_dep_entry("npm", name, version, "package.json"))
    return entries


def _normalize_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def _project_names(root: Path) -> set[str]:
    """读取项目自身名（uv.lock 中排除项目自身条目）。"""

    names: set[str] = set()
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            data = {}
        project = data.get("project") if isinstance(data, dict) else None
        name = project.get("name") if isinstance(project, dict) else None
        if isinstance(name, str) and name.strip():
            names.add(_normalize_name(name))
    package_json = root / "package.json"
    if package_json.is_file():
        try:
            data = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        name = data.get("name") if isinstance(data, dict) else None
        if isinstance(name, str) and name.strip():
            names.add(_normalize_name(name))
    return names


def _uv_lock_entries(root: Path) -> list[dict[str, Any]]:
    """解析 ``uv.lock`` 的 ``[[package]]`` 条目（排除项目自身）。"""

    path = root / "uv.lock"
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return []
    packages = data.get("package") if isinstance(data, dict) else None
    if not isinstance(packages, list):
        return []
    excluded = _project_names(root)
    entries: list[dict[str, Any]] = []
    for item in packages:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        version = item.get("version")
        if not isinstance(name, str) or not name.strip() or not isinstance(version, str) or not version:
            continue
        if _normalize_name(name) in excluded:
            continue
        entries.append(_dep_entry("python", name, f"=={version}", "uv.lock", version=version, resolved=True))
    return entries


def _pnpm_package_key(key: str) -> tuple[str, str] | None:
    """解析 pnpm 锁键：``/name@version`` / ``/@scope/name@version`` / 旧版 ``/name/version``."""

    raw = key.strip().lstrip("/")
    if not raw:
        return None
    if "@" in raw[1:]:
        index = raw.rfind("@")
        name, version = raw[:index], raw[index + 1 :]
    else:
        parts = raw.split("/")
        if len(parts) < 2:
            return None
        name, version = "/".join(parts[:-1]), parts[-1]
    version = version.split("(", 1)[0].strip()
    if not name or not version:
        return None
    return name, version


def _pnpm_importer_specs(data: dict[str, Any]) -> dict[str, str]:
    specs: dict[str, str] = {}
    importers = data.get("importers")
    if not isinstance(importers, dict):
        return specs
    for info in importers.values():
        if not isinstance(info, dict):
            continue
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            mapping = info.get(section)
            if not isinstance(mapping, dict):
                continue
            for name, value in mapping.items():
                if not isinstance(name, str) or not name:
                    continue
                if isinstance(value, dict) and isinstance(value.get("specifier"), str):
                    specs.setdefault(name, str(value["specifier"]))
                elif isinstance(value, str):
                    specs.setdefault(name, value)
    return specs


def _pnpm_lock_entries(root: Path) -> list[dict[str, Any]]:
    """解析 ``pnpm-lock.yaml`` 的 ``packages``（缺失时回退 ``importers`` 声明）。"""

    path = root / "pnpm-lock.yaml"
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(data, dict):
        return []
    specs = _pnpm_importer_specs(data)
    entries: list[dict[str, Any]] = []
    packages = data.get("packages")
    if isinstance(packages, dict):
        for key in sorted(packages):
            if not isinstance(key, str):
                continue
            parsed = _pnpm_package_key(key)
            if parsed is None:
                continue
            name, version = parsed
            requirement = specs.get(name, f"=={version}")
            entries.append(_dep_entry("npm", name, requirement, "pnpm-lock.yaml", version=version, resolved=True))
    if not entries:
        for name, requirement in sorted(specs.items()):
            entries.append(_dep_entry("npm", name, requirement, "pnpm-lock.yaml", resolved=True))
    return entries


def _npm_lock_package_entries(packages: Any) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not isinstance(packages, dict):
        return entries
    for key in sorted(packages):
        if not isinstance(key, str) or "node_modules/" not in key:
            continue
        info = packages[key]
        if not isinstance(info, dict):
            continue
        name = key.rsplit("node_modules/", 1)[1]
        version = info.get("version")
        if not name or not isinstance(version, str) or not version:
            continue
        entries.append(_dep_entry("npm", name, f"=={version}", "package-lock.json", version=version, resolved=True))
    return entries


def _package_lock_entries(root: Path) -> list[dict[str, Any]]:
    """解析 ``package-lock.json``（lockfileVersion 2/3 的 ``packages`` 或 v1 ``dependencies``）。"""

    path = root / "package-lock.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    entries = _npm_lock_package_entries(data.get("packages"))
    if entries:
        return entries
    dependencies = data.get("dependencies")
    if isinstance(dependencies, dict):
        for name in sorted(dependencies):
            info = dependencies[name]
            if not isinstance(name, str) or not isinstance(info, dict):
                continue
            version = info.get("version")
            if not isinstance(version, str) or not version:
                continue
            entries.append(_dep_entry("npm", name, f"=={version}", "package-lock.json", version=version, resolved=True))
    return entries


def collect_dependency_sbom(root: Path) -> list[dict[str, Any]]:
    """汇总包依赖清单：优先锁文件真实依赖，无锁文件时回退声明依赖，按稳定键去重排序。"""

    python_entries = _uv_lock_entries(root) or _python_dependency_entries(root)
    npm_entries = _pnpm_lock_entries(root) or _package_lock_entries(root) or _npm_dependency_entries(root)
    unique: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for entry in [*python_entries, *npm_entries]:
        key = (entry["ecosystem"], entry["name"], str(entry.get("version", "")), entry["requirement"], entry["source"])
        unique[key] = entry
    return [unique[key] for key in sorted(unique)]


def _audit_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUE_VALUES


def audit_strict_enabled() -> bool:
    """是否在发现漏洞时阻断构建（环境变量 ``XADMIN_PACKAGE_AUDIT_STRICT``）。"""

    return _audit_flag(AUDIT_STRICT_ENV)


def _run_audit_command(command: list[str], root: Path) -> tuple[str, Any | None]:
    try:
        completed = subprocess.run(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=_AUDIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "skipped", None
    try:
        return "ok", json.loads(completed.stdout or "")
    except (TypeError, ValueError):
        return "skipped", None


def _parse_pip_audit(data: Any) -> list[dict[str, Any]]:
    dependencies = data.get("dependencies") if isinstance(data, dict) else data
    if not isinstance(dependencies, list):
        return []
    findings: list[dict[str, Any]] = []
    for item in dependencies:
        if not isinstance(item, dict) or not isinstance(item.get("vulns"), list):
            continue
        for vuln in item["vulns"]:
            if not isinstance(vuln, dict):
                continue
            findings.append(
                {
                    "tool": "pip-audit",
                    "name": str(item.get("name") or ""),
                    "version": str(item.get("version") or ""),
                    "id": str(vuln.get("id") or ""),
                    "detail": str(vuln.get("description") or vuln.get("details") or "")[:300],
                }
            )
    return findings


def _parse_npm_audit(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    findings: list[dict[str, Any]] = []
    vulnerabilities = data.get("vulnerabilities")
    if isinstance(vulnerabilities, dict):
        for name in sorted(vulnerabilities):
            info = vulnerabilities[name]
            if not isinstance(info, dict) or str(info.get("severity") or "") == "info":
                continue
            severity = str(info.get("severity") or "")
            findings.append(
                {
                    "tool": "npm",
                    "name": str(name),
                    "version": str(info.get("range") or ""),
                    "id": severity,
                    "detail": f"severity={severity} via={info.get('via')}"[:300],
                }
            )
    advisories = data.get("advisories")
    if isinstance(advisories, dict):
        for advisory in advisories.values():
            if not isinstance(advisory, dict):
                continue
            findings.append(
                {
                    "tool": "npm",
                    "name": str(advisory.get("module_name") or ""),
                    "version": str(advisory.get("findings") or ""),
                    "id": str(advisory.get("id") or ""),
                    "detail": str(advisory.get("title") or "")[:300],
                }
            )
    return findings


def _requirement_lines(text: str) -> list[str]:
    requirements: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        requirements.append(line)
    return requirements


def declared_python_requirements(root: Path) -> list[str]:
    """插件自身声明的 Python 运行时依赖（``pyproject.toml`` dependencies + 包内 requirements*.txt）。

    供 ``pip-audit`` 只审计插件依赖；**不**审计宿主解释器环境。
    """

    requirements: list[str] = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            data = {}
        project = data.get("project") if isinstance(data, dict) else None
        dependencies = project.get("dependencies") if isinstance(project, dict) else None
        if isinstance(dependencies, list):
            requirements.extend(str(item).strip() for item in dependencies if isinstance(item, str) and item.strip())
    candidates = [root / "requirements.txt"]
    requirements_dir = root / "requirements"
    if requirements_dir.is_dir():
        candidates.extend(sorted(requirements_dir.glob("*.txt")))
    for path in candidates:
        if not path.is_file():
            continue
        try:
            requirements.extend(_requirement_lines(path.read_text(encoding="utf-8")))
        except OSError:
            continue
    unique: list[str] = []
    for item in requirements:
        if item not in unique:
            unique.append(item)
    return unique


def run_dependency_audit(root: Path, *, enabled: bool | None = None) -> dict[str, Any]:
    """按需执行依赖漏洞扫描：仅审计插件自身声明的依赖；无声明依赖时明确 skipped。

    Python 依赖通过临时 requirements 文件交给 ``pip-audit -r <file>``，不再无参审计宿主解释器环境。
    返回 ``{status, tools, findings}``，无任何声明依赖时附 ``reason``。
    """

    active = _audit_flag(AUDIT_ENV) if enabled is None else enabled
    if not active:
        return {"status": "skipped", "tools": [], "findings": []}
    tools: list[str] = []
    findings: list[dict[str, Any]] = []
    succeeded = 0
    python_requirements = declared_python_requirements(root)
    if python_requirements and shutil.which("pip-audit"):
        tools.append("pip-audit")
        temp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", prefix="xadmin-pip-audit-", delete=False) as handle:
                handle.write("\n".join(python_requirements) + "\n")
                temp_path = handle.name
            outcome, data = _run_audit_command(["pip-audit", "-f", "json", "-r", temp_path], root)
        finally:
            if temp_path:
                try:
                    Path(temp_path).unlink()
                except OSError:
                    pass
        if outcome == "ok":
            succeeded += 1
            findings.extend(_parse_pip_audit(data))
    if (root / "package.json").is_file() and shutil.which("npm"):
        tools.append("npm")
        outcome, data = _run_audit_command(["npm", "audit", "--json", "--omit=dev"], root)
        if outcome == "ok":
            succeeded += 1
            findings.extend(_parse_npm_audit(data))
    if not tools or succeeded == 0:
        status = "skipped"
    elif findings:
        status = "vulnerable"
    else:
        status = "ok"
    result: dict[str, Any] = {"status": status, "tools": tools, "findings": findings}
    if active and not python_requirements and not tools:
        result["reason"] = "no-declared-dependencies"
    return result
