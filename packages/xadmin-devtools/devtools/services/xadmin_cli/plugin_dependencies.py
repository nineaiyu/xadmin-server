#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""源码插件安装依赖闭包解析：扫描目标 server 清单、校验依赖包真实存在并规划启用项。

只读目标 server（不写配置 / 不复制文件）；缺失依赖以 ``Problem`` 返回，由安装流程决定失败或预览。
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    Problem,
    load_package_manifest,
)

from .plugin_config import PluginConfigError

_REQUIRES_PATTERN = re.compile(r"^(?P<id>[a-z][a-z0-9_-]*)\s*(?P<specifier>.*)$")
_MANIFEST_PATTERNS = ("*/xadmin.json", "packages/*/*/xadmin.json", "plugins/**/xadmin.json")
_SKIP_PARTS = frozenset(
    {
        "__pycache__",
        "node_modules",
        "venv",
        "dist",
        "build",
        ".git",
        ".hg",
        ".svn",
        ".venv",
    }
)


@dataclass(frozen=True)
class ModuleInfo:
    """依赖图中的一个模块声明（owner 为所属包 id）。"""

    id: str
    owner: str
    level: str = "optional"
    depends: tuple[str, ...] = ()


@dataclass(frozen=True)
class PackageInfo:
    """扫描到（或即将安装）的一个包清单及其真实安装状态。"""

    id: str
    kind: str
    assembly: str
    manifest_path: Path
    root: Path
    modules: tuple[ModuleInfo, ...] = ()
    requires: tuple[str, ...] = ()
    is_stub: bool = False


@dataclass(frozen=True)
class DependencyPlan:
    """一次插件安装的依赖闭包与配置启用规划结果。"""

    required_modules: tuple[str, ...] = ()
    dependency_modules: tuple[str, ...] = ()
    required_packages: tuple[str, ...] = ()
    packages_to_enable: tuple[str, ...] = ()
    modules_to_enable: tuple[str, ...] = ()
    missing_modules: tuple[str, ...] = ()
    missing_packages: tuple[str, ...] = ()
    problems: tuple[Problem, ...] = ()


@dataclass
class _ClosureState:
    plugin_id: str
    required_modules: list[str] = field(default_factory=list)
    dependency_modules: list[str] = field(default_factory=list)
    required_packages: list[str] = field(default_factory=list)
    packages_to_enable: list[str] = field(default_factory=list)
    modules_to_enable: list[str] = field(default_factory=list)
    missing_modules: list[str] = field(default_factory=list)
    missing_packages: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    seen_modules: set[str] = field(default_factory=set)

    def add_package(self, package_id: str) -> None:
        if package_id not in self.required_packages:
            self.required_packages.append(package_id)

    def add_package_enable(self, package_id: str) -> None:
        if package_id not in self.packages_to_enable:
            self.packages_to_enable.append(package_id)

    def add_missing_module(self, module_id: str) -> None:
        if module_id in self.missing_modules:
            return
        self.missing_modules.append(module_id)
        self.problems.append(
            Problem(
                code="XADM-PKG-001",
                message=(
                    f"插件 {self.plugin_id} 依赖模块 {module_id}：目标 server 未找到声明该模块的包；"
                    "请先安装提供该模块的源码插件"
                ),
                package=self.plugin_id,
                module=module_id,
            )
        )

    def add_missing_package(self, package_id: str, message: str, *, module: str = "") -> None:
        if package_id in self.missing_packages:
            return
        self.missing_packages.append(package_id)
        self.problems.append(Problem(code="XADM-PKG-001", message=message, package=self.plugin_id, module=module))


def _skip_part(part: str) -> bool:
    lowered = part.lower()
    return (
        part.startswith(".")
        or part in _SKIP_PARTS
        or lowered in {"backup", "backups"}
        or lowered.endswith(("-backup", "-backups", "_backup", "_backups"))
    )


def _is_stub_root(root: Path) -> bool:
    """包清单目录仅有一个顶层 ``xadmin.json``（最小核心导出存根）时视为未安装。"""

    if not root.is_dir():
        return True
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if any(_skip_part(part) for part in relative.parts):
            continue
        files.append(relative)
        if len(files) > 1:
            return False
    return len(files) == 1 and files[0] == Path(MANIFEST_FILENAME)


def _iter_manifest_paths(server_dir: Path) -> list[Path]:
    root = Path(server_dir)
    found: list[Path] = []
    seen: set[str] = set()
    for pattern in _MANIFEST_PATTERNS:
        try:
            candidates = sorted(root.glob(pattern))
        except OSError:
            continue
        for path in candidates:
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(root)
            if any(_skip_part(part) for part in relative.parts):
                continue
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            found.append(path)
    return found


def _module_infos(manifest: PackageManifest) -> tuple[ModuleInfo, ...]:
    return tuple(
        ModuleInfo(
            id=module.id,
            owner=manifest.id,
            level=module.level,
            depends=tuple(module.depends),
        )
        for module in manifest.modules
    )


def _package_info(
    manifest: PackageManifest,
    manifest_path: Path,
    *,
    is_stub: bool | None = None,
) -> PackageInfo:
    root = manifest_path.parent
    stub = _is_stub_root(root) if is_stub is None else is_stub
    return PackageInfo(
        id=manifest.id,
        kind=manifest.kind,
        assembly=manifest.backend.assembly,
        manifest_path=manifest_path,
        root=root,
        modules=_module_infos(manifest),
        requires=tuple(manifest.requires),
        is_stub=stub,
    )


def _discover_packages(server_dir: Path) -> dict[str, PackageInfo]:
    packages: dict[str, PackageInfo] = {}
    for path in _iter_manifest_paths(server_dir):
        try:
            manifest = load_package_manifest(path)
        except PackageManifestError:
            continue
        packages[manifest.id] = _package_info(manifest, path)
    return packages


def _module_index(packages: dict[str, PackageInfo]) -> dict[str, ModuleInfo]:
    index: dict[str, ModuleInfo] = {}
    for package in packages.values():
        for module in package.modules:
            index[module.id] = module
    return index


def _string_items(value: object, key: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [part for part in re.split(r"[,\s]+", value.strip()) if part]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise PluginConfigError(f"{key} 不是列表形态，请手工修正后重试")


def _read_disabled_packages(config_path: Path) -> list[str]:
    try:
        text = Path(config_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginConfigError(f"无法读取配置文件 {config_path}：{exc}") from exc
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PluginConfigError(f"配置文件无法按 YAML 解析：{exc}") from exc
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise PluginConfigError("配置文件顶层不是映射，无法安全解析")
    return _string_items(parsed.get("PACKAGE_DISABLE"), "PACKAGE_DISABLE")


def _parse_requires(manifest: PackageManifest) -> list[str]:
    ids: list[str] = []
    for raw in manifest.requires:
        match = _REQUIRES_PATTERN.match(str(raw).strip())
        if match is None:
            continue
        dep_id = match.group("id")
        if dep_id not in ids:
            ids.append(dep_id)
    return ids


def _record_missing_dependency(
    state: _ClosureState,
    *,
    package_id: str,
    package: PackageInfo | None,
    module: str = "",
) -> None:
    if package is None:
        reason = "未找到包清单"
    elif package.is_stub:
        reason = "目标目录仅有 xadmin.json 清单存根"
    else:
        return
    if module:
        message = (
            f"插件 {state.plugin_id} 依赖模块 {module}，但其所属包 {package_id} 未安装（{reason}）；"
            f"请先安装 {package_id} 源码插件"
        )
    else:
        message = f"插件 {state.plugin_id} 依赖包 {package_id} 未安装（{reason}）；请先安装 {package_id} 源码插件"
    state.add_missing_package(package_id, message, module=module)


def _expand_module_dependency(
    state: _ClosureState,
    *,
    dep: str,
    manifest: PackageManifest,
    package_map: dict[str, PackageInfo],
    module_index: dict[str, ModuleInfo],
    disabled: set[str],
    queue: deque[str],
) -> None:
    info = module_index.get(dep)
    if info is None:
        state.required_modules.append(dep)
        state.dependency_modules.append(dep)
        state.add_missing_module(dep)
        return
    if info.owner == manifest.id:
        state.required_modules.append(dep)
        queue.append(dep)
        return
    owner_id = info.owner
    owner = package_map.get(owner_id)
    state.required_modules.append(dep)
    state.dependency_modules.append(dep)
    state.add_package(owner_id)
    if owner is None or owner.is_stub:
        _record_missing_dependency(state, package_id=owner_id, package=owner, module=dep)
        return
    state.modules_to_enable.append(dep)
    if owner.kind == "official" and owner.assembly == "optional" and owner_id in disabled:
        state.add_package_enable(owner_id)
    queue.append(dep)


def _expand_modules(
    state: _ClosureState,
    *,
    manifest: PackageManifest,
    package_map: dict[str, PackageInfo],
    module_index: dict[str, ModuleInfo],
    disabled: set[str],
) -> None:
    queue: deque[str] = deque()
    for module in manifest.modules:
        state.seen_modules.add(module.id)
        state.required_modules.append(module.id)
        queue.append(module.id)
    while queue:
        current = queue.popleft()
        info = module_index.get(current)
        if info is None:
            continue
        for dep in info.depends:
            if dep in state.seen_modules:
                continue
            state.seen_modules.add(dep)
            _expand_module_dependency(
                state,
                dep=dep,
                manifest=manifest,
                package_map=package_map,
                module_index=module_index,
                disabled=disabled,
                queue=queue,
            )


def _check_requires(
    state: _ClosureState,
    *,
    manifest: PackageManifest,
    package_map: dict[str, PackageInfo],
    disabled: set[str],
) -> None:
    for dep_id in _parse_requires(manifest):
        if dep_id == manifest.id:
            continue
        state.add_package(dep_id)
        package = package_map.get(dep_id)
        if package is None or package.is_stub:
            _record_missing_dependency(state, package_id=dep_id, package=package)
            continue
        if package.kind == "official" and package.assembly == "optional" and dep_id in disabled:
            state.add_package_enable(dep_id)


def resolve_plugin_dependencies(
    manifest: PackageManifest,
    *,
    server_dir: Path,
    config_path: Path,
    source_root: Path | None = None,
) -> DependencyPlan:
    """解析即将安装插件的依赖闭包；不写配置，缺失依赖记录在 ``DependencyPlan.problems``。"""

    _ = source_root  # 来源根由调用方保留；依赖图基于目标 server 与待安装清单合并
    package_map = _discover_packages(Path(server_dir))
    incoming = _package_info(
        manifest,
        manifest.root / MANIFEST_FILENAME,
        is_stub=False,
    )
    package_map[manifest.id] = incoming
    module_index = _module_index(package_map)
    for module in incoming.modules:
        module_index[module.id] = module
    disabled = set(_read_disabled_packages(Path(config_path)))
    state = _ClosureState(plugin_id=manifest.id)
    _expand_modules(
        state,
        manifest=manifest,
        package_map=package_map,
        module_index=module_index,
        disabled=disabled,
    )
    _check_requires(state, manifest=manifest, package_map=package_map, disabled=disabled)
    return DependencyPlan(
        required_modules=tuple(state.required_modules),
        dependency_modules=tuple(state.dependency_modules),
        required_packages=tuple(state.required_packages),
        packages_to_enable=tuple(state.packages_to_enable),
        modules_to_enable=tuple(state.modules_to_enable),
        missing_modules=tuple(state.missing_modules),
        missing_packages=tuple(state.missing_packages),
        problems=tuple(state.problems),
    )


__all__ = [
    "DependencyPlan",
    "ModuleInfo",
    "PackageInfo",
    "resolve_plugin_dependencies",
]
