#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""契约运行时解析与版本协商：提供方、需求与选中结果（纯内存只读结构）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from packaging.version import InvalidVersion, Version

from common.contracts import __all__ as CORE_CONTRACT_NAMES
from common.contracts import disabled_provider_package

if TYPE_CHECKING:
    from .registry import PackageRecord, Problem


@dataclass(frozen=True)
class ContractProvider:
    """契约提供方（核心契约 package 为空串、source 为 ``core``）。"""

    package: str
    name: str
    version: str
    source: str = "package"


@dataclass(frozen=True)
class ContractRequirement:
    """一条契约需求及其协商结果（核心契约 selected_package 为空串）。"""

    package: str
    name: str
    version: str
    resolved: bool
    selected_package: str = ""


@dataclass(frozen=True)
class ContractEntry:
    """单个契约名的提供方、需求与版本协商结果汇总。"""

    name: str
    source: str
    providers: tuple[ContractProvider, ...]
    requirements: tuple[ContractRequirement, ...]
    selected: ContractProvider | None
    resolved: bool


@dataclass(frozen=True)
class ContractResolution:
    """一次契约解析的完整结果：条目（按 name 升序）+ 未解析问题。"""

    entries: tuple[ContractEntry, ...]
    problems: tuple[Problem, ...]


def _major_version(version: str) -> str:
    return version.split(".", 1)[0]


def _version_key(version: str) -> Version:
    try:
        return Version(version)
    except InvalidVersion:
        return Version("0")


def _core_provider(name: str) -> ContractProvider:
    return ContractProvider(package="", name=name, version="1", source="core")


def _sort_providers(providers: Sequence[ContractProvider]) -> list[ContractProvider]:
    ordered = sorted(providers, key=lambda item: item.package)
    ordered.sort(key=lambda item: _version_key(item.version), reverse=True)
    ordered.sort(key=lambda item: 0 if item.source == "core" else 1)
    return ordered


def _select_provider(providers: Sequence[ContractProvider], major: str) -> ContractProvider | None:
    candidates = [item for item in providers if _major_version(item.version) == major]
    if not candidates:
        return None
    candidates.sort(key=lambda item: item.package)
    candidates.sort(key=lambda item: _version_key(item.version), reverse=True)
    return candidates[0]


def _removed_packages() -> frozenset[str]:
    """被 ``PACKAGE_DISABLE`` 摘除的包 id（名单读取口：``availability``）。

    Django 未配置（独立运行的门禁脚本、插件自测）时没有装配可言，按无摘除处理——
    与 ``trust._project_dir`` 读取 ``PROJECT_DIR`` 的兜底同口径。
    """
    from django.core.exceptions import ImproperlyConfigured

    from .availability import disabled_package_ids

    try:
        return disabled_package_ids()
    except ImproperlyConfigured:
        return frozenset()


def _collect_providers(records: Sequence[PackageRecord], removed: frozenset[str]) -> dict[str, list[ContractProvider]]:
    providers: dict[str, list[ContractProvider]] = {}
    for record in records:
        package_id = record.manifest.id
        if package_id in removed:
            continue  # 被摘除的包不在装配中：清单仍在盘上也不算运行期提供方
        for ref in record.manifest.contracts.provides:
            providers.setdefault(ref.name, []).append(
                ContractProvider(package=package_id, name=ref.name, version=ref.version)
            )
    return providers


def _core_name_conflict_problems(records: Sequence[PackageRecord], core_names: set[str]) -> list[Problem]:
    from .registry import Problem

    problems: list[Problem] = []
    for record in records:
        manifest = record.manifest
        if manifest.kind != "third-party":
            continue
        for ref in manifest.contracts.provides:
            if ref.name not in core_names:
                continue
            problems.append(
                Problem(
                    code="XADM-PKG-211",
                    message=f"第三方包 {manifest.id} 不得声明提供核心契约 {ref.name}（核心契约由宿主内核提供）",
                    package=manifest.id,
                    path=record.manifest_path,
                )
            )
    return problems


def _multi_provider_problems(
    providers_by_name: dict[str, list[ContractProvider]],
    path_by_package: dict[str, str],
) -> list[Problem]:
    from .registry import Problem

    problems: list[Problem] = []
    for name in sorted(providers_by_name):
        grouped: dict[str, list[ContractProvider]] = {}
        for provider in providers_by_name[name]:
            grouped.setdefault(_major_version(provider.version), []).append(provider)
        for major in sorted(grouped):
            providers = grouped[major]
            if len(providers) < 2:
                continue
            selected = _select_provider(providers, major)
            assert selected is not None  # 同主版本至少两个提供方，必能选出
            packages = "、".join(sorted(item.package for item in providers))
            problems.append(
                Problem(
                    code="XADM-PKG-210",
                    message=(
                        f"contract {name}@{major} 存在多个同主版本提供方：{packages}"
                        f"（已按最高版本→包名序选择 {selected.package}@{selected.version}）"
                    ),
                    package=selected.package,
                    path=path_by_package.get(selected.package, ""),
                    severity="warning",
                )
            )
    return problems


def _resolve_requirements(
    records: Sequence[PackageRecord],
    package_providers: dict[str, list[ContractProvider]],
    removed: frozenset[str],
) -> tuple[dict[str, list[ContractRequirement]], list[Problem]]:
    from .registry import Problem

    core_names = set(CORE_CONTRACT_NAMES)
    requirements: dict[str, list[ContractRequirement]] = {}
    problems: list[Problem] = []
    for record in records:
        manifest = record.manifest
        if manifest.id in removed:
            continue  # 被摘除的包自身不装配：它的 requires 不构成运行期依赖
        for ref in manifest.contracts.requires:
            if ref.name in core_names:
                # 核心契约只在提供方包在装配中时可用：提供方被摘除后契约缝只剩空实现，
                # 不能据此认定依赖已满足（否则第三方包会被空实现静默满足）
                disabled_package = disabled_provider_package(ref.name)
                requirements.setdefault(ref.name, []).append(
                    ContractRequirement(
                        package=manifest.id,
                        name=ref.name,
                        version=ref.version,
                        resolved=disabled_package is None,
                    )
                )
                if disabled_package is not None:
                    problems.append(
                        Problem(
                            code="XADM-PKG-205",
                            message=(
                                f"contract {ref.name}@{ref.version} 的提供方包 {disabled_package} "
                                "已被 PACKAGE_DISABLE 摘除，核心契约仅余空实现（dependency unavailable）"
                            ),
                            package=manifest.id,
                            path=record.manifest_path,
                        )
                    )
                continue
            selected = _select_provider(package_providers.get(ref.name, ()), _major_version(ref.version))
            if selected is None:
                problems.append(
                    Problem(
                        code="XADM-PKG-205",
                        message=f"contract {ref.name}@{ref.version} 未在核心契约或其他包 provides 中解析",
                        package=manifest.id,
                        path=record.manifest_path,
                    )
                )
                requirement = ContractRequirement(
                    package=manifest.id, name=ref.name, version=ref.version, resolved=False
                )
            else:
                requirement = ContractRequirement(
                    package=manifest.id,
                    name=ref.name,
                    version=ref.version,
                    resolved=True,
                    selected_package=selected.package,
                )
            requirements.setdefault(ref.name, []).append(requirement)
    return requirements, problems


def resolve_contracts(records: Sequence[PackageRecord]) -> ContractResolution:
    """解析全部契约的提供方与需求并做同主版本版本协商（只读，不访问数据库）。

    - 同主版本存在多个包提供方时产出一条告警级 ``XADM-PKG-210``（选择仍确定性：
      最高版本 → 包名序）；
    - 第三方包 ``provides`` 与核心契约同名时产出错误级 ``XADM-PKG-211``；
    - 无提供方满足需求时产出错误级 ``XADM-PKG-205``。

    结果随部署态变化：被 ``PACKAGE_DISABLE`` 摘除的包不参与提供、其自身 ``requires``
    也不计入；其核心契约在契约缝只剩空实现，任何包对它的 ``contracts.requires`` 按
    依赖未满足报 ``XADM-PKG-205``（已有注入覆盖的契约不受摘除影响）。Django 未配置
    （独立运行的门禁脚本、插件自测）时按无摘除处理。
    """

    core_names = set(CORE_CONTRACT_NAMES)
    removed = _removed_packages()
    providers_by_name = _collect_providers(records, removed)
    path_by_package: dict[str, str] = {}
    for record in records:
        path_by_package.setdefault(record.manifest.id, record.manifest_path)
    requirements_by_name, missing_problems = _resolve_requirements(records, providers_by_name, removed)
    problems = [
        *_core_name_conflict_problems(records, core_names),
        *_multi_provider_problems(providers_by_name, path_by_package),
        *missing_problems,
    ]
    names = sorted(set(providers_by_name) | set(requirements_by_name))
    entries: list[ContractEntry] = []
    for name in names:
        is_core = name in core_names
        providers = list(providers_by_name.get(name, ()))
        if is_core:
            providers.append(_core_provider(name))
        ordered_providers = tuple(_sort_providers(providers))
        requirements = sorted(
            requirements_by_name.get(name, ()),
            key=lambda item: (item.package, item.version),
        )
        entries.append(
            ContractEntry(
                name=name,
                source="core" if is_core else "package",
                providers=ordered_providers,
                requirements=tuple(requirements),
                selected=ordered_providers[0] if ordered_providers else None,
                resolved=all(item.resolved for item in requirements),
            )
        )
    return ContractResolution(entries=tuple(entries), problems=tuple(problems))
