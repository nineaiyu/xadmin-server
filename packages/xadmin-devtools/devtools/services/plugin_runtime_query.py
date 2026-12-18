#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件宿主的只读查询面（列表 / 单插件状态 / 健康快照）."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.capability import list_capabilities
from common.core.package import PackageManifest, Problem, manifest_to_dict, runtime_requires_restart
from devtools.services.plugin_runtime_integrity import integrity_status_map
from devtools.services.plugin_runtime_store import problem_dict

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager


class RuntimeQueryMixin:
    """列表 / 状态 / 健康快照（依赖宿主核心属性与 ``_discover_locked``）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _manifests: dict[str, PackageManifest]
    _order: tuple[str, ...]
    _manifest_errors: list[Problem]

    if TYPE_CHECKING:

        @property
        def problems(self) -> list[Problem]: ...

        def _discover_locked(self) -> list[PackageManifest]: ...

        def _enabled_ids_locked(self) -> set[str]: ...

        def is_watching(self) -> bool: ...

        def watch_stats(self) -> dict[str, Any]: ...

    def _plugin_error(self, package_id: str, status: Any) -> str:
        messages: list[str] = []
        if status is not None and status.last_error:
            messages.append(str(status.last_error))
        for item in self.problems:
            if item.package == package_id:
                messages.append(f"[{item.code}] {item.message}")
        return "; ".join(dict.fromkeys(messages))

    def _integrity_status_map_locked(self, package_ids: list[str]) -> dict[str, str]:
        """批量复核本地完整性状态（失败 / 未托管 / off 策略均回落 skipped）。"""

        try:
            return integrity_status_map(package_ids, self._root)
        except Exception:  # noqa: BLE001 完整性查询异常不得阻断列表 / 健康输出
            return {}

    def _plugin_entry_locked(
        self,
        package_id: str,
        enabled_ids: set[str],
        integrity_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        manifest = self._manifests.get(package_id)
        status = self._manager.get(package_id)
        if status is not None:
            state = str(status.state)
        elif package_id in enabled_ids:
            state = "enabled"
        else:
            state = "discovered"
        path = str(manifest.root) if manifest is not None else (status.path if status is not None else "")
        version = manifest.version if manifest is not None else (status.version if status is not None else "")
        # requires_restart：清单显式声明需重启，或包带 Django-app 形态（backend.apps 非空）——
        # 模型 / 迁移 / 种子需宿主重启装配，不能只靠 runtime 热重载。
        requires_restart = runtime_requires_restart(manifest) if manifest is not None else False
        return {
            "id": package_id,
            "version": version,
            "state": state,
            "enabled": state == "enabled",
            "desired_enabled": package_id in enabled_ids,
            "available": manifest is not None,
            "runtime_capabilities": list(manifest.runtime.capabilities) if manifest is not None else [],
            "requires_restart": requires_restart,
            "path": path,
            "error": self._plugin_error(package_id, status),
            "integrity": (integrity_map or {}).get(package_id, "skipped"),
        }

    def _invalid_entry_locked(self, package_id: str) -> dict[str, Any]:
        errors = [item for item in self._manifest_errors if item.package == package_id]
        message = "; ".join(f"[{item.code}] {item.message}" for item in errors)
        path = errors[0].path if errors and errors[0].path else ""
        return {
            "id": package_id,
            "version": "",
            "state": "invalid",
            "enabled": False,
            "desired_enabled": False,
            "available": False,
            "runtime_capabilities": [],
            "requires_restart": False,
            "path": path,
            "error": message,
            "integrity": "skipped",
        }

    def _list_plugins_locked(self) -> list[dict[str, Any]]:
        enabled_ids = self._enabled_ids_locked()
        ids = list(self._order)
        ids.extend(package_id for package_id in sorted(self._manifests) if package_id not in self._order)
        invalid_ids = sorted(
            {
                item.package
                for item in self._manifest_errors
                if item.package and item.package not in self._manifests and item.package not in ids
            }
        )
        integrity_map = self._integrity_status_map_locked(ids)
        entries = [self._plugin_entry_locked(package_id, enabled_ids, integrity_map) for package_id in ids]
        entries.extend(self._invalid_entry_locked(package_id) for package_id in invalid_ids)
        return entries

    def list_plugins(self) -> list[dict[str, Any]]:
        """列出运行时插件（含 ``state`` / ``enabled`` / ``available`` / ``runtime_capabilities`` / ``requires_restart`` 等）。"""

        with self._lock:
            self._discover_locked()
            return self._list_plugins_locked()

    def _plugin_extensions_locked(self, package_id: str) -> list[dict[str, Any]]:
        registry = self._manager.extension_registry
        items: list[dict[str, Any]] = []
        for spec in registry.list_points():
            for contribution in registry.list_contributions(spec.point_id):
                if contribution.package != package_id:
                    continue
                items.append(
                    {
                        "point_id": spec.point_id,
                        "contribution_id": contribution.contribution_id,
                        "version": contribution.version,
                        "priority": contribution.priority,
                        "metadata": dict(contribution.metadata),
                    }
                )
        return items

    def status(self, plugin_id: str) -> dict[str, Any]:
        """单插件状态：清单摘要 + 启用态 + 管理器状态 / 健康 + 贡献与登记计数。"""

        with self._lock:
            self._discover_locked()
            manifest = self._manifests.get(plugin_id)
            status = self._manager.get(plugin_id)
            if manifest is None and status is None:
                problem = Problem(code="XADM-PKG-301", message=f"未找到运行时插件：{plugin_id}", package=plugin_id)
                return {
                    "ok": False,
                    "id": plugin_id,
                    "plugin": None,
                    "runtime_capabilities": [],
                    "requires_restart": False,
                    "error": problem.message,
                    "problems": [problem_dict(problem)],
                }
            entry = self._plugin_entry_locked(
                plugin_id,
                self._enabled_ids_locked(),
                self._integrity_status_map_locked([plugin_id]),
            )
            described = self._manager.describe(plugin_id) if status is not None else {}
            registered = dict(described.get("registered", {}))
            capabilities = sorted(name for name, record in list_capabilities().items() if record.package == plugin_id)
            return {
                "ok": True,
                "id": plugin_id,
                "name": manifest.name if manifest is not None else "",
                "version": entry["version"],
                "kind": manifest.kind if manifest is not None else "",
                "description": manifest.description if manifest is not None else "",
                "path": entry["path"],
                "state": entry["state"],
                "enabled": entry["enabled"],
                "desired_enabled": entry["desired_enabled"],
                "available": entry["available"],
                "runtime_capabilities": entry["runtime_capabilities"],
                "requires_restart": entry["requires_restart"],
                "integrity": entry["integrity"],
                "error": entry["error"],
                "manifest": manifest_to_dict(manifest) if manifest is not None else None,
                "plugin": entry,
                "manager_status": status.to_dict() if status is not None else None,
                "registered": registered,
                "service_count": int(registered.get("services", 0)),
                "extensions": self._plugin_extensions_locked(plugin_id),
                "capabilities": capabilities,
                "health": self._manager.health(),
                "watcher": self.watch_stats(),
                "problems": [],
            }

    def health(self) -> dict[str, Any]:
        """宿主健康快照：插件计数 / 顺序 / 错误 / 轮询状态与统计 / 管理器健康。"""

        with self._lock:
            self._discover_locked()
            plugins = self._list_plugins_locked()
            problems = self.problems
            counts = {
                "total": len(plugins),
                "available": sum(1 for item in plugins if item["available"]),
                "enabled": sum(1 for item in plugins if item["enabled"]),
                "errors": sum(1 for item in plugins if item["error"]),
            }
            return {
                "ok": not problems and counts["errors"] == 0,
                "root": str(self._root),
                "watching": self.is_watching(),
                "watcher": self.watch_stats(),
                "order": list(self._order),
                "counts": counts,
                "plugins": plugins,
                "problems": [problem_dict(item) for item in problems],
                "manager": self._manager.health(),
            }
