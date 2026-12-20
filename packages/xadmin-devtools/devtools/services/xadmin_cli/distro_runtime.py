#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin distro verify --runtime-dir`` 运行期只读对账（锁 vs 运行时根 / 当前生效模块）."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from common.core.modules import resolve_modules
from common.core.package import PackageManifestError, load_package_manifest
from devtools.services.plugin_runtime_store import read_state, state_file

__all__ = ["reconcile_runtime"]


def _runtime_manifests(root: Path) -> tuple[dict[str, Any], list[str]]:
    manifests: dict[str, Any] = {}
    drift: list[str] = []
    if not root.is_dir():
        return {}, [f"运行时根目录不存在：{root}"]
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        try:
            manifest = load_package_manifest(entry)
        except (PackageManifestError, OSError, ValueError) as exc:
            drift.append(f"运行时根清单非法（{entry.name}）：{exc}")
            continue
        manifests[str(manifest.id)] = manifest
    return manifests, drift


def reconcile_runtime(lock: dict[str, Any], runtime_dir: str | Path) -> tuple[dict[str, Any], list[str]]:
    """对比锁与运行时根 / 当前生效模块，返回 ``(runtime_info, drift_lines)``。"""

    root = Path(runtime_dir).expanduser()
    manifests, drift = _runtime_manifests(root)
    state_present = state_file(root).is_file()
    enabled_ids = set(read_state(root)["enabled"]) if state_present else set(manifests)
    info: dict[str, Any] = {
        "dir": str(root),
        "state_file": str(state_file(root)),
        "state_present": state_present,
        "enabled_source": "file-state" if state_present else "manifests",
        "enabled_packages": sorted(enabled_ids),
        "packages": {package_id: str(item.version) for package_id, item in sorted(manifests.items())},
        "module_source": "resolve_modules()（进程生效解析，含后台覆盖行；读取失败回退部署基线）",
    }
    try:
        resolution = resolve_modules()
    except ImproperlyConfigured as exc:
        drift.append(f"无法解析当前生效模块：{exc}")
        info["modules_enabled"] = []
        info["modules_disabled"] = []
    else:
        info["modules_enabled"] = sorted(resolution.enabled)
        info["modules_disabled"] = sorted(resolution.disabled)
        locked_modules = lock.get("modules") or {}
        locked_enabled = set(locked_modules.get("enabled") or [])
        locked_disabled = set(locked_modules.get("disabled") or [])
        if locked_enabled != set(resolution.enabled):
            missing = sorted(locked_enabled - set(resolution.enabled))
            extra = sorted(set(resolution.enabled) - locked_enabled)
            drift.append(f"运行时生效模块不一致：缺少 {', '.join(missing) or '无'}；多出 {', '.join(extra) or '无'}")
        if locked_disabled != set(resolution.disabled):
            missing = sorted(locked_disabled - set(resolution.disabled))
            extra = sorted(set(resolution.disabled) - locked_disabled)
            drift.append(f"运行时停用模块不一致：缺少 {', '.join(missing) or '无'}；多出 {', '.join(extra) or '无'}")
    lock_packages = {
        str(item.get("id") or ""): item
        for item in lock.get("packages") or []
        if isinstance(item, dict) and item.get("id")
    }
    active = {package_id: manifests[package_id] for package_id in enabled_ids if package_id in manifests}
    for package_id in sorted(set(lock_packages) - set(active)):
        version = str((lock_packages.get(package_id) or {}).get("version") or "")
        drift.append(f"运行时根缺少包 {package_id}（锁内版本 {version}）")
    for package_id in sorted(set(active) - set(lock_packages)):
        drift.append(f"运行时根多出未登记包 {package_id}（版本 {active[package_id].version}）")
    for package_id in sorted(set(lock_packages) & set(active)):
        locked_version = str((lock_packages.get(package_id) or {}).get("version") or "")
        runtime_version = str(active[package_id].version or "")
        if locked_version != runtime_version:
            drift.append(f"包 {package_id} 版本不一致：锁内 {locked_version}，运行时 {runtime_version}")
    return info, drift
