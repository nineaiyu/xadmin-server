#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件目录发现与依赖排序（宿主 mixin）.

从运行时根目录扫描 ``xadmin.json`` 清单、校验并求拓扑序；非法清单 / 依赖问题只记录为
问题列表，不抛异常。宿主实际加载由 ``RuntimePluginHost.sync()`` 完成。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from common.core.package import (
    MANIFEST_FILENAME,
    PackageManifest,
    PackageManifestError,
    Problem,
    host_version,
    load_package_manifest,
    validate_package_manifest,
)
from common.core.plugin.dependencies import resolve_plugin_order
from common.plugin_sdk import PLUGIN_SDK_VERSION
from common.utils import get_logger

logger = get_logger(__name__)


class RuntimeDiscoveryMixin:
    """运行时插件目录发现 / 清单校验 / 依赖排序（依赖宿主 ``_root`` 与状态字段）."""

    _root: Path
    _lock: Any
    _manifests: dict[str, PackageManifest]
    _manifest_errors: list[Problem]
    _resolution_problems: list[Problem]
    _order: tuple[str, ...]

    def _load_dir_manifest(self, entry: Path, collected: list[PackageManifest], errors: list[Problem]) -> None:
        # 同时支持平铺包目录（``<dir>/xadmin.json``）与脚手架分发型目录
        # （``<dir>/<pkg>/xadmin.json``，唯一内层清单），由 load_package_manifest 统一解析。
        try:
            manifest = load_package_manifest(entry)
        except (PackageManifestError, OSError, ValueError) as exc:
            code = getattr(exc, "code", "") or "XADM-PKG-101"
            errors.append(Problem(code=code, message=str(exc), package=entry.name, path=str(entry)))
            return
        manifest_file = Path(manifest.root) / MANIFEST_FILENAME
        problems = validate_package_manifest(manifest)
        if problems:
            for item in problems:
                errors.append(
                    Problem(
                        code=item.code,
                        message=item.message,
                        package=item.package or manifest.id,
                        module=item.module,
                        path=item.path or str(manifest_file),
                    )
                )
            return
        collected.append(manifest)

    def _discover_locked(self) -> list[PackageManifest]:
        manifest_errors: list[Problem] = []
        collected: list[PackageManifest] = []
        if self._root.is_dir():
            for entry in sorted(self._root.iterdir(), key=lambda item: item.name):
                if entry.name.startswith(".") or not entry.is_dir():
                    continue
                self._load_dir_manifest(entry, collected, manifest_errors)
        resolution = resolve_plugin_order(
            collected,
            host_version=host_version(),
            sdk_version=PLUGIN_SDK_VERSION,
        )
        by_id: dict[str, PackageManifest] = {}
        for manifest in collected:
            by_id.setdefault(manifest.id, manifest)
        ordered: list[PackageManifest] = []
        for package_id in resolution.order:
            found = by_id.get(package_id)
            if found is not None:
                ordered.append(found)
        ordered.extend(by_id[package_id] for package_id in sorted(by_id) if package_id not in resolution.order)
        self._manifests = {item.id: item for item in ordered}
        self._manifest_errors = manifest_errors
        self._resolution_problems = [
            Problem(code=item.code, message=item.message, package=item.package, module=item.module)
            for item in resolution.problems
        ]
        self._order = tuple(resolution.order)
        return ordered

    def discover(self) -> list[PackageManifest]:
        """扫描运行时根目录清单并按依赖求解排序（非法清单 / 依赖问题只记录不抛）。"""

        with self._lock:
            return self._discover_locked()
