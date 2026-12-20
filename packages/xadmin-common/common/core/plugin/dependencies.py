#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件依赖自动求解：包级依赖校验与拓扑排序.

求解对象是清单的 ``requires``（形如 ``<package-id>[<PEP 440 约束>]``），
``modules[].depends`` 引用的是模块 id 而非包 id，不在本求解器内建边，模块级依赖
/ 环检测仍由包注册表校验（``common.core.package.validation``）负责。

问题码沿用统一包校验语义：

- ``XADM-PKG-201``：package id 重复（同一 id 只采用首个清单，重复项记问题）；
- ``XADM-PKG-208``：``backend.apps`` 中的 Django app label 跨包重复
  （``XADM-PKG-202`` 在包注册表校验中保留给「模块 id 重复」，避免同码异义）；
- ``XADM-PKG-203``：``requires`` 格式非法、依赖缺失或版本约束不满足；
- ``XADM-PKG-206`` / ``XADM-PKG-103``：``host`` / ``sdk.backend`` 兼容区间不满足或非法；
- ``XADM-PKG-213``：package 依赖存在环（环上包从 ``order`` 中剥离，环路径记入问题）；
  ``XADM-PKG-207`` 保留给模块级依赖环（见包注册表校验）。

问题码常量与包注册表校验统一来自
``common.core.package.issue_codes``（单一事实源）。

排序结果确定：无依赖冲突时按 package id 升序（Kahn 算法 + 最小堆）；存在问题时
``DependencyResolution.ok`` 为 ``False``，``missing`` / ``cycles`` 给出结构化摘要。
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from common.core.package import (
    BackendDeclaration,
    PackageManifest,
    PackageManifestError,
    load_package_manifest,
)
from common.core.package.dependency_graph import find_dependency_cycles
from common.core.package.issue_codes import CODE_COMPATIBILITY as CODE_COMPATIBILITY
from common.core.package.issue_codes import CODE_DEPENDENCY as CODE_DEPENDENCY
from common.core.package.issue_codes import CODE_DUPLICATE_APP as CODE_DUPLICATE_APP
from common.core.package.issue_codes import CODE_DUPLICATE_PACKAGE as CODE_DUPLICATE_PACKAGE
from common.core.package.issue_codes import CODE_INVALID_CONSTRAINT as CODE_INVALID_CONSTRAINT
from common.core.package.issue_codes import CODE_MANIFEST as CODE_MANIFEST
from common.core.package.issue_codes import CODE_PACKAGE_CYCLE

_MANIFEST_INPUT = (PackageManifest, Mapping, str, Path)
_REQUIRES_PATTERN = re.compile(r"^(?P<id>[a-z][a-z0-9_-]*)\s*(?P<specifier>.*)$")

#: package 依赖环问题码（兼容既有导出名；模块依赖环仍为 ``XADM-PKG-207``）
CODE_CYCLE = CODE_PACKAGE_CYCLE


@dataclass(frozen=True)
class DependencyProblem:
    """一条依赖求解问题（``package`` 为触发问题的包，``module`` 预留模块定位）。"""

    code: str
    message: str
    package: str = ""
    module: str = ""


@dataclass(frozen=True)
class DependencyResolution:
    """依赖求解结果：拓扑序 + 问题列表 + 缺失依赖 / 环路径摘要。"""

    order: tuple[str, ...] = ()
    problems: tuple[DependencyProblem, ...] = ()
    missing: tuple[str, ...] = ()
    cycles: tuple[tuple[str, ...], ...] = ()

    @property
    def ok(self) -> bool:
        """是否无任何问题（``True`` 表示可安全按 ``order`` 加载）。"""
        return not self.problems


def _as_sources(manifests: Any) -> list[Any]:
    if isinstance(manifests, _MANIFEST_INPUT):
        return [manifests]
    if isinstance(manifests, bytes):
        raise TypeError("manifests 不支持 bytes")
    return list(manifests)


def _str_tuple(data: Mapping[str, Any], key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    value = data.get(key)
    if value is None:
        return default
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError(f"清单字段 {key} 必须是字符串数组")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"清单字段 {key} 的元素必须是字符串")
        items.append(item.strip())
    return tuple(items)


def _optional_text(data: Mapping[str, Any], key: str, default: str = "") -> str:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"清单字段 {key} 必须是字符串")
    return value.strip()


def _backend_apps(data: Mapping[str, Any]) -> tuple[str, ...]:
    raw = data.get("backend")
    if raw is None:
        return ()
    if not isinstance(raw, Mapping):
        raise ValueError("清单字段 backend 必须是对象")
    return _str_tuple(raw, "apps")


def _sdk_backend(data: Mapping[str, Any]) -> str:
    raw = data.get("sdk")
    if raw is None:
        return _optional_text(data, "sdk_backend")
    if isinstance(raw, str):
        return raw.strip()
    if not isinstance(raw, Mapping):
        raise ValueError("清单字段 sdk 必须是对象或字符串")
    return _optional_text(raw, "backend")


def manifest_from_mapping(data: Mapping[str, Any]) -> PackageManifest:
    """把清单映射（``xadmin.json`` 形状或精简字段）转换为 :class:`PackageManifest`。"""
    package_id = _optional_text(data, "id")
    version = _optional_text(data, "version")
    if not package_id or not version:
        raise ValueError("清单映射缺少必填字段 id / version")
    name = _optional_text(data, "name", package_id) or package_id
    return PackageManifest(
        id=package_id,
        name=name,
        version=version,
        host=_optional_text(data, "host"),
        sdk_backend=_sdk_backend(data),
        requires=_str_tuple(data, "requires"),
        backend=BackendDeclaration(apps=_backend_apps(data)),
    )


def normalize_manifest(source: PackageManifest | Mapping[str, Any] | str | Path) -> PackageManifest:
    """统一把求解输入归一化为 :class:`PackageManifest`（路径经 ``load_package_manifest``）。"""
    if isinstance(source, PackageManifest):
        return source
    if isinstance(source, Mapping):
        return manifest_from_mapping(source)
    if isinstance(source, (str, Path)):
        return load_package_manifest(Path(source))
    raise TypeError(f"unsupported manifest source: {type(source).__name__}")


def _check_constraint(
    label: str,
    spec: str,
    current: str,
    package_id: str,
    add: Any,
) -> None:
    if not spec.strip() or not current.strip():
        return
    try:
        specifier = SpecifierSet(spec)
    except InvalidSpecifier:
        add(CODE_INVALID_CONSTRAINT, f"{label} {spec!r} 不是合法的版本约束", package_id)
        return
    try:
        current_version = Version(current)
    except InvalidVersion:
        add(CODE_COMPATIBILITY, f"当前版本号 {current!r} 不可解析，无法校验 {label} 约束 {spec}", package_id)
        return
    if not specifier.contains(current_version, prereleases=True):
        add(CODE_COMPATIBILITY, f"{label} 约束 {spec} 不包含当前版本 {current}", package_id)


def _version_problem(specifier_text: str, target_version: str) -> str | None:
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


def _parse_requires(
    manifest: PackageManifest,
    by_id: Mapping[str, PackageManifest],
    add: Any,
    missing: set[str],
) -> dict[str, list[str]]:
    from common.core.package.availability import disabled_package_ids

    removed = disabled_package_ids()
    edges: dict[str, list[str]] = {manifest.id: []}
    for raw in manifest.requires:
        text = raw.strip() if isinstance(raw, str) else ""
        match = _REQUIRES_PATTERN.match(text)
        if not match:
            add(CODE_DEPENDENCY, f"requires 项 {raw!r} 格式非法（应为 包id 或 包id+版本约束）", manifest.id)
            continue
        dep_id = match.group("id")
        specifier = match.group("specifier").strip()
        if dep_id in removed:
            # 被 PACKAGE_DISABLE 摘除的官方包不在装配中：清单在盘上也不算已满足依赖
            # （与 registry 级校验 validation._check_package_requires 同码同口径）
            missing.add(dep_id)
            add(CODE_DEPENDENCY, f"package 依赖未满足：{dep_id} 已被 PACKAGE_DISABLE 摘除", manifest.id)
            continue
        target = by_id.get(dep_id)
        if target is None:
            missing.add(dep_id)
            add(CODE_DEPENDENCY, f"package 依赖缺失：{dep_id}", manifest.id)
            continue
        reason = _version_problem(specifier, target.version)
        if reason:
            add(CODE_DEPENDENCY, f"package 依赖 {dep_id} 不满足：{reason}", manifest.id)
            continue
        edges[manifest.id].append(dep_id)
    return edges


def _topological_order(
    by_id: Mapping[str, PackageManifest], requires: Mapping[str, list[str]]
) -> tuple[list[str], set[str]]:
    """Kahn 拓扑排序（最小 id 优先）；返回 (已排序节点, 未出队节点集合)。"""
    dependents: dict[str, list[str]] = {node: [] for node in by_id}
    indegree: dict[str, int] = {node: 0 for node in by_id}
    for node, deps in requires.items():
        for dep in deps:
            if dep in dependents:
                dependents[dep].append(node)
                indegree[node] += 1
    heap = [node for node, degree in indegree.items() if degree == 0]
    heapq.heapify(heap)
    ordered: list[str] = []
    while heap:
        node = heapq.heappop(heap)
        ordered.append(node)
        for dependent in dependents[node]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(heap, dependent)
    remaining = set(by_id) - set(ordered)
    return ordered, remaining


def _check_apps(manifests: Iterable[PackageManifest], add: Any) -> None:
    owners: dict[str, str] = {}
    for manifest in manifests:
        for app in manifest.backend.apps:
            first = owners.get(app)
            if first is None:
                owners[app] = manifest.id
                continue
            if first != manifest.id:
                add(CODE_DUPLICATE_APP, f"backend.apps 重复：{app}（已由包 {first} 声明）", manifest.id)


def resolve_plugin_order(
    manifests: Iterable[PackageManifest | Mapping[str, Any] | str | Path],
    *,
    host_version: str = "",
    sdk_version: str = "",
) -> DependencyResolution:
    """求解插件加载顺序（依赖在前；无依赖冲突时按 package id 升序）。"""
    problems: list[DependencyProblem] = []
    missing: set[str] = set()

    def add(code: str, message: str, package: str = "") -> None:
        problems.append(DependencyProblem(code=code, message=message, package=package))

    by_id: dict[str, PackageManifest] = {}
    for index, source in enumerate(_as_sources(manifests)):
        try:
            manifest = normalize_manifest(source)
        except PackageManifestError as exc:
            add(exc.code, f"清单加载失败：{exc}")
            continue
        except (ValueError, OSError) as exc:
            add(CODE_MANIFEST, f"清单加载失败：{exc}")
            continue
        if manifest.id in by_id:
            add(CODE_DUPLICATE_PACKAGE, f"package id 重复：{manifest.id}（第 {index + 1} 个清单）", manifest.id)
            continue
        by_id[manifest.id] = manifest

    requires_by_pkg: dict[str, list[str]] = {}
    for package_id in sorted(by_id):
        manifest = by_id[package_id]
        if host_version:
            _check_constraint("host", manifest.host, host_version, package_id, add)
        if sdk_version:
            _check_constraint("sdk.backend", manifest.sdk_backend, sdk_version, package_id, add)
        requires_by_pkg[package_id] = _parse_requires(manifest, by_id, add, missing)[package_id]

    _check_apps([by_id[package_id] for package_id in sorted(by_id)], add)
    ordered, remaining = _topological_order(by_id, requires_by_pkg)
    cycles = find_dependency_cycles(requires_by_pkg, remaining) if remaining else []
    for cycle in cycles:
        rendered = " -> ".join((*cycle, cycle[0]))
        add(CODE_CYCLE, f"package 依赖存在环：{rendered}", cycle[0])

    unique_problems = tuple(
        sorted(set(problems), key=lambda item: (item.package, item.code, item.message, item.module))
    )
    return DependencyResolution(
        order=tuple(ordered),
        problems=unique_problems,
        missing=tuple(sorted(missing)),
        cycles=tuple(cycles),
    )


class PluginDependencyResolver:
    """可复用的依赖求解器：保存清单来源与宿主 / SDK 版本，``resolve()`` 可重复调用。"""

    def __init__(
        self,
        manifests: Iterable[PackageManifest | Mapping[str, Any] | str | Path] = (),
        *,
        host_version: str = "",
        sdk_version: str = "",
    ) -> None:
        self._sources = tuple(_as_sources(manifests))
        self.host_version = host_version
        self.sdk_version = sdk_version

    @property
    def sources(self) -> tuple[Any, ...]:
        return self._sources

    def resolve(self) -> DependencyResolution:
        return resolve_plugin_order(self._sources, host_version=self.host_version, sdk_version=self.sdk_version)

    def order(self) -> tuple[str, ...]:
        return self.resolve().order


def load_order(
    manifests: Iterable[PackageManifest | Mapping[str, Any] | str | Path],
    *,
    host_version: str = "",
    sdk_version: str = "",
) -> tuple[str, ...]:
    """薄封装：返回求解后的加载顺序（问题详情用 :func:`resolve_plugin_order` 查看）。"""
    return resolve_plugin_order(manifests, host_version=host_version, sdk_version=sdk_version).order
