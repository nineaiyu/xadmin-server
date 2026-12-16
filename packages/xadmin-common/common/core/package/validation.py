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

from common.contracts import __all__ as CORE_CONTRACT_NAMES
from common.core import plugin_manifest

from .manifest import validate_package_manifest
from .models import PackageManifest

if TYPE_CHECKING:
    from .registry import PackageRecord, Problem

_REQUIRES_PATTERN = re.compile(r"^(?P<id>[a-z][a-z0-9_-]*)\s*(?P<specifier>.*)$")


def _problem(code: str, message: str, package: str = "", module: str = "", path: str = "") -> Problem:
    from .registry import Problem

    return Problem(code=code, message=message, package=package, module=module, path=path)


def _sdk_backend_version() -> str:
    from common.plugin_sdk import PLUGIN_SDK_VERSION

    return PLUGIN_SDK_VERSION


def _check_manifest_fields(
    records: Sequence[PackageRecord], host_version: str, sdk_backend_version: str
) -> list[Problem]:
    host = host_version or plugin_manifest.host_version()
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
        problems.append(
            _problem(
                "XADM-PKG-201",
                f"package id 重复：{package_id}（来源 {record.source}）",
                package=package_id,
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
                    "XADM-PKG-202",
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
    problems: list[Problem] = []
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
                        "XADM-PKG-203",
                        f"requires 项 {raw!r} 格式非法（应为 包id 或 包id+版本约束）",
                        package=manifest.id,
                        path=record.manifest_path,
                    )
                )
                continue
            dep_id = match.group("id")
            specifier = match.group("specifier").strip()
            target = by_id.get(dep_id)
            if target is None:
                problems.append(
                    _problem(
                        "XADM-PKG-203",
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
                        "XADM-PKG-203",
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
                        "XADM-PKG-204",
                        f"模块 {module.id} 依赖的模块 {dep} 不存在",
                        package=record.manifest.id,
                        module=module.id,
                        path=record.manifest_path,
                    )
                )
    return problems


def _major_version(version: str) -> str:
    return version.split(".", 1)[0]


def _check_contracts(records: Sequence[PackageRecord]) -> list[Problem]:
    problems: list[Problem] = []
    core_names = set(CORE_CONTRACT_NAMES)
    provided: dict[str, set[str]] = {}
    for record in records:
        for ref in record.manifest.contracts.provides:
            provided.setdefault(ref.name, set()).add(_major_version(ref.version))
    for record in records:
        manifest = record.manifest
        for ref in manifest.contracts.requires:
            if ref.name in core_names:
                continue
            majors = provided.get(ref.name)
            if majors is not None and _major_version(ref.version) in majors:
                continue
            problems.append(
                _problem(
                    "XADM-PKG-205",
                    f"contract {ref.name}@{ref.version} 未在核心契约或其他包 provides 中解析",
                    package=manifest.id,
                    path=record.manifest_path,
                )
            )
    return problems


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
                    "XADM-PKG-207",
                    f"模块依赖存在环：{rendered}",
                    package=record.manifest.id,
                    module=module_id,
                    path=record.manifest_path,
                )
            )
    return problems


def validate_package_registry(
    records: Sequence[PackageRecord],
    host_version: str = "",
    sdk_backend_version: str = "",
) -> list[Problem]:
    """注册表级校验：清单字段 + id 冲突 + 依赖/契约解析 + 模块环检测。"""

    problems: list[Problem] = []
    problems.extend(_check_manifest_fields(records, host_version, sdk_backend_version))
    problems.extend(_check_package_duplicates(records))
    problems.extend(_check_module_duplicates(records))
    problems.extend(_check_package_requires(records))
    problems.extend(_check_module_depends(records))
    problems.extend(_check_contracts(records))
    problems.extend(_check_module_cycles(records))
    return problems
