#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件启用 / 禁用 / 热重载操作（宿主 mixin，状态持久化与失败回滚）."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import PackageManifest, Problem
from common.utils import get_logger
from devtools.services.plugin_runtime_store import problem_dict, read_state, safe_problem, write_state

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager


logger = get_logger(__name__)


class RuntimeOpsMixin:
    """启用 / 禁用 / 重载（依赖宿主同步与查询方法）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _manifests: dict[str, PackageManifest]
    _order: tuple[str, ...]

    if TYPE_CHECKING:

        def _discover_locked(self) -> list[PackageManifest]: ...

        def sync(self) -> dict[str, Any]: ...

        def _list_plugins_locked(self) -> list[dict[str, Any]]: ...

        def _plugin_entry_locked(self, package_id: str, enabled_ids: set[str]) -> dict[str, Any]: ...

        def _blocking_problems(self, package_id: str) -> list[Problem]: ...

        @property
        def order(self) -> tuple[str, ...]: ...

    def _missing_result_locked(self, package_id: str, action: str) -> dict[str, Any]:
        problem = Problem(code="XADM-PKG-301", message=f"未找到运行时插件：{package_id}", package=package_id)
        return {
            "ok": False,
            "action": action,
            "id": package_id,
            "plugin": None,
            "error": problem.message,
            "problems": [problem_dict(problem)],
            "order": list(self._order),
            "plugins": self._list_plugins_locked(),
        }

    def _state_failure_locked(
        self,
        action: str,
        package_id: str,
        exc: OSError,
        previous: list[str],
    ) -> dict[str, Any]:
        problem = Problem(code="XADM-PKG-409", message=f"写入状态文件失败：{exc}", package=package_id)
        return {
            "ok": False,
            "action": action,
            "id": package_id,
            "plugin": self._plugin_entry_locked(package_id, set(previous)),
            "error": problem.message,
            "problems": [problem_dict(problem)],
            "order": list(self._order),
            "plugins": self._list_plugins_locked(),
        }

    def _operation_result_locked(self, action: str, package_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        plugin = next((item for item in payload["plugins"] if item["id"] == package_id), None)
        return {
            "ok": bool(plugin and not plugin["error"]),
            "action": action,
            "id": package_id,
            "plugin": plugin,
            "error": plugin["error"] if plugin else "",
            "problems": payload["problems"],
            "order": payload["order"],
            "plugins": payload["plugins"],
        }

    def _rollback_state_locked(self, package_id: str, previous: list[str]) -> None:
        try:
            write_state(self._root, previous)
        except OSError:
            logger.exception("回滚运行时插件状态失败：%s", package_id)
        try:
            self.sync()
        except Exception:  # noqa: BLE001 回滚后的状态对账失败仅记录，不影响上层结果
            logger.exception("回滚后同步运行时插件失败：%s", package_id)

    def enable(self, plugin_id: str) -> dict[str, Any]:
        """启用插件：校验存在与依赖 → 持久化启用意图 → 同步加载（失败回滚状态文件）。"""

        with self._lock:
            self._discover_locked()
            if plugin_id not in self._manifests:
                return self._missing_result_locked(plugin_id, "enable")
            blocking = self._blocking_problems(plugin_id)
            if blocking:
                return {
                    "ok": False,
                    "action": "enable",
                    "id": plugin_id,
                    "plugin": self._plugin_entry_locked(plugin_id, set(read_state(self._root)["enabled"])),
                    "error": "; ".join(f"[{item.code}] {item.message}" for item in blocking),
                    "problems": [problem_dict(item) for item in blocking],
                    "order": list(self._order),
                    "plugins": self._list_plugins_locked(),
                }
            previous = read_state(self._root)["enabled"]
            updated = previous if plugin_id in previous else [*previous, plugin_id]
            try:
                write_state(self._root, updated)
            except OSError as exc:
                return self._state_failure_locked("enable", plugin_id, exc, previous)
            payload = self.sync()
            result = self._operation_result_locked("enable", plugin_id, payload)
            plugin = result["plugin"]
            if not result["ok"] or not (plugin and plugin["enabled"]):
                self._rollback_state_locked(plugin_id, previous)
                if not result["error"] and plugin:
                    result["error"] = plugin["error"]
                result["ok"] = False
            return result

    def disable(self, plugin_id: str) -> dict[str, Any]:
        """禁用插件：持久化移除启用意图并停用 / 卸载（失败回滚状态文件）。"""

        with self._lock:
            self._discover_locked()
            if plugin_id not in self._manifests and self._manager.get(plugin_id) is None:
                return self._missing_result_locked(plugin_id, "disable")
            previous = read_state(self._root)["enabled"]
            updated = [item for item in previous if item != plugin_id]
            try:
                write_state(self._root, updated)
            except OSError as exc:
                return self._state_failure_locked("disable", plugin_id, exc, previous)
            payload = self.sync()
            result = self._operation_result_locked("disable", plugin_id, payload)
            plugin = result["plugin"]
            if plugin is not None and plugin["enabled"]:
                self._rollback_state_locked(plugin_id, previous)
                result["ok"] = False
                result["error"] = result["error"] or "禁用未生效"
            elif result["error"]:
                result["ok"] = False
            return result

    def reload(self, plugin_id: str) -> dict[str, Any]:
        """热重载插件（未注册时先按磁盘清单同步注册，未启用则仅校验 / 刷新描述符）。"""

        with self._lock:
            self._discover_locked()
            if plugin_id not in self._manifests and self._manager.get(plugin_id) is None:
                return self._missing_result_locked(plugin_id, "reload")
            if self._manager.get(plugin_id) is None:
                self.sync()
            if self._manager.get(plugin_id) is None:
                return self._missing_result_locked(plugin_id, "reload")
            try:
                status = self._manager.reload(plugin_id)
            except Exception as exc:  # noqa: BLE001 重载失败转结构化结果（旧状态由管理器回滚）
                problem = safe_problem(plugin_id, exc)
                return {
                    "ok": False,
                    "action": "reload",
                    "id": plugin_id,
                    "plugin": self._plugin_entry_locked(plugin_id, set(read_state(self._root)["enabled"])),
                    "error": problem.message,
                    "problems": [problem_dict(problem)],
                    "order": list(self._order),
                    "plugins": self._list_plugins_locked(),
                }
            plugin = self._plugin_entry_locked(plugin_id, set(read_state(self._root)["enabled"]))
            return {
                "ok": not plugin["error"],
                "action": "reload",
                "id": plugin_id,
                "plugin": plugin,
                "state": str(status.state),
                "version": status.version,
                "error": plugin["error"],
                "problems": [],
                "order": list(self._order),
                "plugins": self._list_plugins_locked(),
            }
