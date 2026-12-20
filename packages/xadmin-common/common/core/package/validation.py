#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""注册表级校验：清单字段 + id 冲突 + 依赖/契约解析 + 模块环检测。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from .dependency_graph import find_dependency_cycles
from .issue_codes import (
    CODE_DEPENDENCY,
    CODE_DUPLICATE_MODULE,
    CODE_DUPLICATE_PACKAGE,
    CODE_MISSING_MODULE,
    CODE_MODULE_CYCLE,
    CODE_PACKAGE_CYCLE,
)
from .manifest import host_version as package_host_version
from .manifest import validate_package_manifest
from .models import PackageManifest

if TYPE_CHECKING:
    from .registry import PackageRecord, Problem

_REQUIRES_PATTERN = re.compile(r"^(?P<id>[a-z][a-z0-9_-]*)\s*(?P<specifier>.*)$")


def _problem(
    code: str,
    message: str,
    package: str = "",
    module: str = "",
    path: str = "",
    *,
    related_path: str = "",
    severity: str = "error",
) -> Problem:
    from .registry import Problem

    return Problem(
        code=code,
        message=message,
        package=package,
        module=module,
        path=path,
        severity=severity,
        related_path=related_path,
    )


def _sdk_backend_version() -> str:
    from common.plugin_sdk import PLUGIN_SDK_VERSION

    return PLUGIN_SDK_VERSION


def _check_manifest_fields(
    records: Sequence[PackageRecord], host_version: str, sdk_backend_version: str
) -> list[Problem]:
    host = host_version or package_host_version()
    sdk = sdk_backend_version or _sdk_backend_version()
    problems: list[Problem] = []
    for record in records:
        for problem in validate_package_manifest(record.manifest, host_version=host, sdk_backend_version=sdk):
            if record.manifest_path and not problem.path:
                problem = replace(problem, path=record.manifest_path)
            problems.append(problem)
    return problems


def _check_package_duplicates(records: Sequence[PackageRecord]) -> list[Problem]:
    problems: list[Problem] = []
    seen: dict[str, PackageRecord] = {}
    for record in records:
        package_id = record.manifest.id
        if package_id not in seen:
            seen[package_id] = record
            continue
        first = seen[package_id]
        first_path = first.manifest_path or first.source
        duplicate_path = record.manifest_path or record.source
        problems.append(
            _problem(
                CODE_DUPLICATE_PACKAGE,
                f"package id 重复：{package_id}（先出现：{first_path}；被拒：{duplicate_path}）",
                package=package_id,
                path=record.manifest_path or duplicate_path,
                related_path=first.manifest_path or first_path,
            )
        )
    return problems


def _check_frontend_package_duplicates(records: Sequence[PackageRecord]) -> list[Problem]:
    """可选 ``frontend.package`` 非空时跨包唯一（缺省字段不参与）。"""

    problems: list[Problem] = []
    seen: dict[str, PackageRecord] = {}
    for record in records:
        name = (record.manifest.frontend.package or "").strip()
        if not name:
            continue
        first = seen.get(name)
        if first is None:
            seen[name] = record
            continue
        problems.append(
            _problem(
                CODE_DUPLICATE_PACKAGE,
                f"前端包名 frontend.package 重复：{name}（已由包 {first.manifest.id} 声明）",
                package=record.manifest.id,
                path=record.manifest_path,
            )
        )
    return problems


def _check_module_duplicates(records: Sequence[PackageRecord]) -> list[Problem]:
    problems: list[Problem] = []
    seen: dict[str, PackageRecord] = {}
    for record in records:
        for module in record.manifest.modules:
            first = seen.get(module.id)
            if first is None:
                seen[module.id] = record
                continue
            problems.append(
                _problem(
                    CODE_DUPLICATE_MODULE,
                    f"模块 id 重复：{module.id}（已由包 {first.manifest.id} 声明）",
                    package=record.manifest.id,
                    module=module.id,
                    path=record.manifest_path,
                )
            )
    return problems


def _requires_version_problem(specifier_text: str, target_version: str) -> str | None:
    if not specifier_text:
        return None
    try:
        specifier = SpecifierSet(specifier_text)
    except InvalidSpecifier:
        return f"版本约束 {specifier_text!r} 非法"
    try:
        target = Version(target_version)
    except InvalidVersion:
        return f"目标包版本 {target_version!r} 不是合法的 PEP 440 版本"
    if not specifier.contains(target, prereleases=True):
        return f"目标包版本 {target_version} 不满足约束 {specifier_text}"
    return None


def _check_package_requires(records: Sequence[PackageRecord]) -> list[Problem]:
    from .availability import disabled_package_ids

    problems: list[Problem] = []
    removed = disabled_package_ids()
    by_id: dict[str, PackageManifest] = {}
    for record in records:
        by_id.setdefault(record.manifest.id, record.manifest)
    for record in records:
        manifest = record.manifest
        for raw in manifest.requires:
            text = raw.strip() if isinstance(raw, str) else ""
            match = _REQUIRES_PATTERN.match(text)
            if not match:
                problems.append(
                    _problem(
                        CODE_DEPENDENCY,
                        f"requires 项 {raw!r} 格式非法（应为 包id 或 包id+版本约束）",
                        package=manifest.id,
                        path=record.manifest_path,
                    )
                )
                continue
            dep_id = match.group("id")
            specifier = match.group("specifier").strip()
            if dep_id in removed:
                # 被 PACKAGE_DISABLE 摘除的官方包不在装配中：清单仍在盘上也不算已满足依赖
                problems.append(
                    _problem(
                        CODE_DEPENDENCY,
                        f"package 依赖未满足：{dep_id} 已被 PACKAGE_DISABLE 摘除",
                        package=manifest.id,
                        path=record.manifest_path,
                    )
                )
                continue
            target = by_id.get(dep_id)
            if target is None:
                problems.append(
                    _problem(
                        CODE_DEPENDENCY,
                        f"package 依赖缺失：{dep_id}",
                        package=manifest.id,
                        path=record.manifest_path,
                    )
                )
                continue
            reason = _requires_version_problem(specifier, target.version)
            if reason:
                problems.append(
                    _problem(
                        CODE_DEPENDENCY,
                        f"package 依赖 {dep_id} 不满足：{reason}",
                        package=manifest.id,
                        path=record.manifest_path,
                    )
                )
    return problems


def _check_module_depends(records: Sequence[PackageRecord]) -> list[Problem]:
    problems: list[Problem] = []
    all_ids = {module.id for record in records for module in record.manifest.modules}
    for record in records:
        for module in record.manifest.modules:
            for dep in module.depends:
                if dep in all_ids:
                    continue
                problems.append(
                    _problem(
                        CODE_MISSING_MODULE,
                        f"模块 {module.id} 依赖的模块 {dep} 不存在",
                        package=record.manifest.id,
                        module=module.id,
                        path=record.manifest_path,
                    )
                )
    return problems


def _check_contracts(records: Sequence[PackageRecord]) -> list[Problem]:
    from .contracts import resolve_contracts

    return list(resolve_contracts(records).problems)


def _module_graph(records: Sequence[PackageRecord]) -> tuple[dict[str, PackageRecord], dict[str, list[str]]]:
    owners: dict[str, PackageRecord] = {}
    for record in records:
        for module in record.manifest.modules:
            owners.setdefault(module.id, record)
    graph: dict[str, list[str]] = {module_id: [] for module_id in owners}
    for record in records:
        for module in record.manifest.modules:
            for dep in module.depends:
                if dep in graph and dep not in graph[module.id]:
                    graph[module.id].append(dep)
    return owners, graph


def _find_module_cycles(graph: dict[str, list[str]]) -> list[tuple[str, ...]]:
    color: dict[str, int] = {node: 0 for node in graph}
    stack: list[str] = []
    cycles: list[tuple[str, ...]] = []
    seen: set[frozenset[str]] = set()

    def visit(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for dep in graph[node]:
            if color[dep] == 0:
                visit(dep)
            elif color[dep] == 1:
                cycle = tuple(stack[stack.index(dep) :])
                key = frozenset(cycle)
                if key not in seen:
                    seen.add(key)
                    cycles.append(cycle)
        stack.pop()
        color[node] = 2

    for node in graph:
        if color[node] == 0:
            visit(node)
    return cycles


def _check_module_cycles(records: Sequence[PackageRecord]) -> list[Problem]:
    owners, graph = _module_graph(records)
    problems: list[Problem] = []
    for cycle in _find_module_cycles(graph):
        rendered = " -> ".join((*cycle, cycle[0]))
        for module_id in cycle:
            record = owners[module_id]
            problems.append(
                _problem(
                    CODE_MODULE_CYCLE,
                    f"模块依赖存在环：{rendered}",
                    package=record.manifest.id,
                    module=module_id,
                    path=record.manifest_path,
                )
            )
    return problems


def _check_package_cycles(records: Sequence[PackageRecord]) -> list[Problem]:
    """包级 ``requires`` 成环检测（复用 ``dependency_graph.find_dependency_cycles``）。"""
    by_id: dict[str, PackageManifest] = {}
    path_by_id: dict[str, str] = {}
    for record in records:
        if record.manifest.id not in by_id:
            by_id[record.manifest.id] = record.manifest
            path_by_id[record.manifest.id] = record.manifest_path
    graph: dict[str, list[str]] = {package_id: [] for package_id in by_id}
    for package_id, manifest in by_id.items():
        for raw in manifest.requires:
            text = raw.strip() if isinstance(raw, str) else ""
            match = _REQUIRES_PATTERN.match(text)
            if match and match.group("id") in by_id and match.group("id") not in graph[package_id]:
                graph[package_id].append(match.group("id"))
    problems: list[Problem] = []
    for cycle in find_dependency_cycles(graph):
        rendered = " -> ".join((*cycle, cycle[0]))
        problems.append(
            _problem(
                CODE_PACKAGE_CYCLE,
                f"package 依赖存在环：{rendered}",
                package=cycle[0],
                path=path_by_id.get(cycle[0], ""),
            )
        )
    return problems


def validate_package_registry(
    records: Sequence[PackageRecord],
    host_version: str = "",
    sdk_backend_version: str = "",
) -> list[Problem]:
    """注册表级校验：清单字段 + id 冲突 + 依赖/契约解析 + 模块/包环检测。"""

    problems: list[Problem] = []
    problems.extend(_check_manifest_fields(records, host_version, sdk_backend_version))
    problems.extend(_check_package_duplicates(records))
    problems.extend(_check_frontend_package_duplicates(records))
    problems.extend(_check_module_duplicates(records))
    problems.extend(_check_package_requires(records))
    problems.extend(_check_package_cycles(records))
    problems.extend(_check_module_depends(records))
    problems.extend(_check_contracts(records))
    problems.extend(_check_module_cycles(records))
    return problems
