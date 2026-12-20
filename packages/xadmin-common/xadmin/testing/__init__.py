# -*- coding: utf-8 -*-
"""二开插件测试辅助（``xadmin.testing``）。

给插件作者的最小、零数据库依赖测试夹具：直接复用内核的包清单与注册表校验
（``common.core.package``），把问题列表转成带问题码的 ``AssertionError``。典型用法::

    from pathlib import Path

    from xadmin.testing import assert_package_manifest, assert_package_registry

    def test_manifest():
        manifest = assert_package_manifest(
            Path(__file__).parents[1] / "xadmin.json",
            host_version="6.0.0",
            sdk_backend_version="1",
        )
        assert manifest.id == "my-notes"

    def test_registry():
        assert_package_registry(
            [Path(__file__).parents[1] / "xadmin.json", other_manifest],
            host_version="6.0.0",
            sdk_backend_version="1",
        )

版本参数留空时与内核校验同口径（跳过版本区间比对），不会隐式读取宿主 settings。
本模块不在 import 期加载 Django / 内核重型依赖，函数内按需解析。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from common.core.package import PackageManifest, PackageRecord, Problem

__all__ = [
    "PluginTestCase",
    "assert_package_manifest",
    "assert_package_registry",
    "build_test_registry",
    "reset_capabilities",
    "reset_container",
    "reset_event_handlers",
    "reset_extension_points",
    "reset_permission_audit_hooks",
    "reset_plugin_manager",
    "reset_runtime_routes",
    "reset_sandbox_manager",
    "reset_storage_backend",
]

#: 进程级重置夹具：名字 → 提供方模块（仅按需解析，import 期不加载内核重型依赖）
_RESET_FIXTURES: dict[str, str] = {
    "reset_capabilities": "common.core.capability",
    "reset_container": "common.core.plugin.container",
    "reset_event_handlers": "common.core.events",
    "reset_extension_points": "common.core.plugin.extension_points",
    "reset_permission_audit_hooks": "common.core.plugin.permissions",
    "reset_plugin_manager": "common.core.plugin.lifecycle",
    "reset_runtime_routes": "common.core.plugin.routes",
    "reset_sandbox_manager": "common.core.plugin.sandbox",
    "reset_storage_backend": "common.core.plugin.storage",
}


def __getattr__(name: str) -> Any:
    """按需解析测试夹具（PEP 562）：首次访问后缓存为模块属性。"""

    if name == "PluginTestCase":
        from .plugin_case import PluginTestCase

        globals()[name] = PluginTestCase
        return PluginTestCase
    module_path = _RESET_FIXTURES.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(module_path), name)
    globals()[name] = value
    return value


def _format_problems(problems: Iterable[Problem]) -> str:
    lines: list[str] = []
    for problem in problems:
        text = f"[{problem.code}] {problem.message}"
        extras: list[str] = []
        if problem.package:
            extras.append(f"package={problem.package}")
        if problem.module:
            extras.append(f"module={problem.module}")
        if problem.path:
            extras.append(f"path={problem.path}")
        if extras:
            text = f"{text}（{'，'.join(extras)}）"
        lines.append(text)
    return "\n".join(lines)


def _coerce_manifest(target: PackageManifest | str | Path) -> PackageManifest:
    from common.core.package import PackageManifest, load_package_manifest

    if isinstance(target, PackageManifest):
        return target
    return load_package_manifest(target)


def _coerce_record(
    entry: PackageRecord | PackageManifest | str | Path,
    *,
    source: str,
    registered: bool,
) -> PackageRecord:
    from common.core.package import PackageRecord

    if isinstance(entry, PackageRecord):
        return entry
    manifest = _coerce_manifest(entry)
    return PackageRecord(
        manifest=manifest,
        source=source,
        entry=manifest.id,
        manifest_path="",
        registered=registered,
    )


def assert_package_manifest(
    target: PackageManifest | str | Path,
    *,
    host_version: str = "",
    sdk_backend_version: str = "",
) -> PackageManifest:
    """加载并校验单个包清单；校验失败抛出带问题码的 ``AssertionError``，成功返回清单。

    ``target`` 可传 ``PackageManifest`` 实例、``xadmin.json`` 文件路径或包目录 / 分发根。
    ``host_version`` / ``sdk_backend_version`` 为空串时跳过对应版本区间比对（与内核
    ``validate_package_manifest`` 同口径）。
    """

    from common.core.package import PackageManifestError, validate_package_manifest

    try:
        manifest = _coerce_manifest(target)
    except PackageManifestError as exc:
        raise AssertionError(f"包清单加载失败（{exc.code}）：{exc}") from exc
    problems = validate_package_manifest(
        manifest,
        host_version=host_version,
        sdk_backend_version=sdk_backend_version,
    )
    if problems:
        raise AssertionError(f"包清单校验失败（{len(problems)} 个问题）：\n{_format_problems(problems)}")
    return manifest


def build_test_registry(
    manifests: Iterable[PackageManifest | str | Path],
    *,
    source: str = "test",
    registered: bool = True,
) -> list[PackageRecord]:
    """把测试用清单列表组装成 ``PackageRecord`` 注册表（不校验、不访问数据库）。"""

    return [_coerce_record(entry, source=source, registered=registered) for entry in manifests]


def assert_package_registry(
    entries: Iterable[PackageRecord | PackageManifest | str | Path],
    *,
    host_version: str = "",
    sdk_backend_version: str = "",
    source: str = "test",
    registered: bool = True,
) -> list[PackageRecord]:
    """组装并校验注册表（重复 id / 依赖缺失 / 模块环 / 契约冲突等）；通过则返回记录列表。"""

    from common.core.package import validate_package_registry

    records = [_coerce_record(entry, source=source, registered=registered) for entry in entries]
    problems = validate_package_registry(
        records,
        host_version=host_version,
        sdk_backend_version=sdk_backend_version,
    )
    if problems:
        raise AssertionError(f"包注册表校验失败（{len(problems)} 个问题）：\n{_format_problems(problems)}")
    return records
