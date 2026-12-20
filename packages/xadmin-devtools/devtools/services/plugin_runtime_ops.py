#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件启用 / 禁用 / 热重载操作（宿主 mixin，状态持久化与失败回滚）."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.package import PackageManifest, Problem
from common.utils import get_logger
from devtools.services.plugin_artifact_store import find_package_artifact_sha
from devtools.services.plugin_audit import record_plugin_audit
from devtools.services.plugin_control_plane import get_installation, update_installation
from devtools.services.plugin_runtime_actor import with_actor
from devtools.services.plugin_runtime_control import (
    ControlPlaneBusyError,
    control_plane_lock,
    control_plane_problem,
    request_package_reload,
    reset_activation,
)
from devtools.services.plugin_runtime_history import archive_target, latest_history, prune_history
from devtools.services.plugin_runtime_store import (
    BACKEND_DB,
    problem_dict,
    read_state,
    read_state_for,
    safe_problem,
    state_lock,
    update_state_for,
    write_state,
)

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager


logger = get_logger(__name__)


class RuntimeOpsMixin:
    """启用 / 禁用 / 重载 / 回滚（依赖宿主同步与查询方法）。"""

    _lock: Any
    _root: Path
    _manager: PluginRuntimeManager
    _manifests: dict[str, PackageManifest]
    _order: tuple[str, ...]
    state_backend: str

    if TYPE_CHECKING:

        def _discover_locked(self) -> list[PackageManifest]: ...

        def sync(self, *, actor: Any = None) -> dict[str, Any]: ...

        def _list_plugins_locked(self) -> list[dict[str, Any]]: ...

        def _plugin_entry_locked(self, package_id: str, enabled_ids: set[str]) -> dict[str, Any]: ...

        def _blocking_problems(self, package_id: str) -> list[Problem]: ...

        def _reload_integrity_problems_locked(self, package_id: str) -> list[Problem]: ...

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

    def _rollback_problem_locked(self, plugin_id: str, problem: Problem) -> dict[str, Any]:
        self._discover_locked()
        return {
            "ok": False,
            "action": "rollback",
            "id": plugin_id,
            "plugin": self._plugin_entry_locked(plugin_id, set(self._safe_enabled_locked())),
            "error": problem.message,
            "problems": [problem_dict(problem)],
            "order": list(self._order),
            "plugins": self._list_plugins_locked(),
        }

    def _restore_installation_fields(self, plugin_id: str, previous: dict[str, Any] | None) -> None:
        """把安装记录的版本 / 制品摘要恢复为回滚前值（失败仅告警）。"""

        if previous is None:
            return
        fields = {key: previous.get(key) for key in ("version", "artifact_sha256") if previous.get(key) is not None}
        if fields and not update_installation(plugin_id, **fields):
            logger.warning("恢复回滚前安装记录失败：package=%s fields=%s", plugin_id, sorted(fields))

    def _prepare_installation_for_rollback_locked(self, plugin_id: str) -> None:
        """先让安装记录指向已恢复的历史版本，避免同步时用新版摘要校验旧目录."""

        current = get_installation(plugin_id)
        if current is None:
            return
        self._discover_locked()
        manifest = self._manifests.get(plugin_id)
        version = str(manifest.version or "").strip() if manifest is not None else ""
        if not version:
            return
        sha = find_package_artifact_sha(plugin_id, version)
        if not sha:
            # 无匹配制品时不能沿用新版本摘要：先清空锚点让同步按未锚定跳过，回滚完成后再写回版本。
            if not update_installation(plugin_id, artifact_sha256=""):
                logger.warning("回滚前清空安装记录摘要失败：package=%s version=%s", plugin_id, version)
            return
        if not update_installation(plugin_id, version=version, artifact_sha256=sha):
            logger.warning("回滚前更新安装记录失败：package=%s version=%s", plugin_id, version)

    def _restore_after_failed_rollback(
        self,
        target_dir: Path,
        history: Path,
        archived: Path | None,
        plugin_id: str = "",
        previous_installation: dict[str, Any] | None = None,
    ) -> None:
        """回滚后同步失败：把刚恢复的历史版本换回历史目录，并把原版本换回目标目录。"""

        if plugin_id:
            self._restore_installation_fields(plugin_id, previous_installation)
        try:
            if archived is not None and archived.exists():
                if target_dir.exists():
                    os.replace(target_dir, history)
                os.replace(archived, target_dir)
            elif target_dir.exists():
                os.replace(target_dir, history)
        except OSError:
            logger.warning("回滚失败后恢复原插件目录失败：%s", target_dir, exc_info=True)
        try:
            self.sync()
        except Exception:  # noqa: BLE001 恢复后的状态对账失败仅记录，不掩盖回滚失败
            logger.warning("回滚失败后恢复状态对账失败：%s", target_dir, exc_info=True)

    def _sync_installation_after_rollback_locked(self, plugin_id: str, plugin: dict[str, Any] | None) -> None:
        """回滚成功后把恢复出的版本与匹配制品 sha 写回安装记录（失败仅告警，不阻断回滚结果）。"""

        version = str((plugin or {}).get("version") or "").strip()
        if not version:
            manifest = self._manifests.get(plugin_id)
            version = str(manifest.version or "").strip() if manifest is not None else ""
        if not version:
            return
        try:
            current = get_installation(plugin_id)
            if current is None:
                return
            sha = find_package_artifact_sha(plugin_id, version)
            if not sha and str(current.get("version") or "").strip() == version:
                sha = str(current.get("artifact_sha256") or "").strip().lower()
            if not update_installation(plugin_id, version=version, artifact_sha256=sha):
                logger.warning("回滚后更新安装记录失败：package=%s version=%s", plugin_id, version)
        except Exception as exc:  # noqa: BLE001 安装记录更新失败不阻断回滚结果
            logger.warning("回滚后更新安装记录异常：package=%s error=%s", plugin_id, str(exc))

    def _rollback_locked(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        self._discover_locked()
        target_dir = self._root / plugin_id
        if plugin_id not in self._manifests and self._manager.get(plugin_id) is None and not target_dir.exists():
            return self._missing_result_locked(plugin_id, "rollback")
        history = latest_history(self._root, plugin_id)
        if history is None:
            problem = Problem(code="XADM-PKG-409", message=f"没有可回滚的历史版本：{plugin_id}", package=plugin_id)
            return self._rollback_problem_locked(plugin_id, problem)
        if target_dir.exists() and not target_dir.is_dir():
            problem = Problem(
                code="XADM-PKG-409", message=f"目标路径不是目录：{target_dir}", package=plugin_id, path=str(target_dir)
            )
            return self._rollback_problem_locked(plugin_id, problem)
        manifest = self._manifests.get(plugin_id)
        current_version = manifest.version if manifest is not None else ""
        previous_installation = get_installation(plugin_id)
        archived: Path | None = None
        try:
            archived = archive_target(self._root, target_dir, plugin_id, current_version)
            os.replace(history, target_dir)
        except OSError as exc:
            if archived is not None and archived.exists() and not target_dir.exists():
                try:
                    os.replace(archived, target_dir)
                except OSError:
                    pass
            problem = Problem(
                code="XADM-PKG-409",
                message=f"回滚插件目录失败：{exc}",
                package=plugin_id,
                path=str(target_dir),
            )
            return self._rollback_problem_locked(plugin_id, problem)
        self._prepare_installation_for_rollback_locked(plugin_id)
        previous_suspended = getattr(self, "_artifact_sync_suspended", False)
        self._artifact_sync_suspended = True
        try:
            payload = self.sync(actor=actor)
        except Exception as exc:  # noqa: BLE001 同步异常按回滚失败处理并尝试恢复原版本
            self._artifact_sync_suspended = previous_suspended
            self._restore_after_failed_rollback(target_dir, history, archived, plugin_id, previous_installation)
            problem = Problem(
                code="XADM-PKG-409",
                message=f"回滚后同步失败，已恢复原版本：{exc}",
                package=plugin_id,
            )
            return self._rollback_problem_locked(plugin_id, problem)
        self._artifact_sync_suspended = previous_suspended
        plugin = next((item for item in payload["plugins"] if item["id"] == plugin_id), None)
        if plugin is None or plugin["error"]:
            self._restore_after_failed_rollback(target_dir, history, archived, plugin_id, previous_installation)
            message = (
                plugin["error"] if plugin is not None and plugin["error"] else f"回滚后未找到运行时插件：{plugin_id}"
            )
            problem = Problem(
                code="XADM-PKG-409",
                message=f"回滚后同步失败，已恢复原版本：{message}",
                package=plugin_id,
            )
            return self._rollback_problem_locked(plugin_id, problem)
        prune_history(self._root, plugin_id)
        self._sync_installation_after_rollback_locked(plugin_id, plugin)
        return self._operation_result_locked("rollback", plugin_id, payload)

    def rollback(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        """回滚插件到上一历史版本：保留启用状态，同步失败换回原版本并返回结构化失败。"""

        with self._lock:
            try:
                with control_plane_lock(owner=f"rollback:{plugin_id}"):
                    result = self._rollback_locked(plugin_id, actor=actor)
            except ControlPlaneBusyError as exc:
                result = self._rollback_problem_locked(plugin_id, control_plane_problem(exc, plugin_id))
        self._audit_operation(result, actor=actor)
        return result

    def _state_failure_locked(
        self,
        action: str,
        package_id: str,
        exc: BaseException,
        previous: list[str],
    ) -> dict[str, Any]:
        prefix = "写入控制面状态失败" if self.state_backend == BACKEND_DB else "写入状态文件失败"
        problem = Problem(code="XADM-PKG-409", message=f"{prefix}：{exc}", package=package_id)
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

    def _reload_problem_result_locked(self, plugin_id: str, problems: list[Problem]) -> dict[str, Any]:
        return {
            "ok": False,
            "action": "reload",
            "id": plugin_id,
            "plugin": self._plugin_entry_locked(plugin_id, set(self._read_enabled_locked())),
            "error": problems[0].message,
            "problems": [problem_dict(item) for item in problems],
            "order": list(self._order),
            "plugins": self._list_plugins_locked(),
        }

    def _control_busy_result_locked(self, action: str, package_id: str, exc: ControlPlaneBusyError) -> dict[str, Any]:
        """控制面租约被他处占用时返回结构化失败结果（问题码 ``XADM-PKG-409``）。"""

        problem = control_plane_problem(exc, package_id)
        self._discover_locked()
        return {
            "ok": False,
            "action": action,
            "id": package_id,
            "plugin": self._plugin_entry_locked(package_id, set(self._safe_enabled_locked())),
            "error": problem.message,
            "problems": [problem_dict(problem)],
            "order": list(self._order),
            "plugins": self._list_plugins_locked(),
        }

    def _read_enabled_locked(self) -> list[str]:
        """按状态后端读取启用意图列表。"""

        return list(read_state_for(self._root, self.state_backend)["enabled"])

    def _safe_enabled_locked(self) -> list[str]:
        try:
            return self._read_enabled_locked()
        except Exception:  # noqa: BLE001 读取状态失败时回退空列表用于结果展示
            return []

    def _apply_intent_locked(self, mutate: Callable[[list[str]], list[str]]) -> list[str]:
        """持久化启用意图（DB 走原子读改写 + 代次；文件走状态锁），返回写入前的启用列表。"""

        previous: list[str]
        if self.state_backend == BACKEND_DB:
            previous = self._read_enabled_locked()
            update_state_for(self._root, mutate, BACKEND_DB)
            return previous
        with state_lock(self._root):
            previous = list(read_state(self._root)["enabled"])
            write_state(self._root, mutate(list(previous)))
            return previous

    def _rollback_state_locked(self, package_id: str, previous: list[str]) -> None:
        # 跨进程合并回滚：只撤销本次操作对 package_id 的意图变更，保留其他进程的并发写入
        def _merge(current: list[str]) -> list[str]:
            if package_id in previous and package_id not in current:
                return [*current, package_id]
            if package_id not in previous and package_id in current:
                return [item for item in current if item != package_id]
            return current

        try:
            if self.state_backend == BACKEND_DB:
                update_state_for(self._root, _merge, BACKEND_DB)
            else:
                with state_lock(self._root):
                    current = read_state(self._root)["enabled"]
                    merged = _merge(current)
                    if merged != current:
                        write_state(self._root, merged)
        except Exception:  # noqa: BLE001 回滚状态失败仅记录，不影响上层结果
            logger.exception("回滚运行时插件状态失败：%s", package_id)
        try:
            self.sync()
        except Exception:  # noqa: BLE001 回滚后的状态对账失败仅记录，不影响上层结果
            logger.exception("回滚后同步运行时插件失败：%s", package_id)

    def _audit_operation(self, result: dict[str, Any], *, actor: Any = None) -> None:
        plugin = result.get("plugin") or {}
        record_plugin_audit(
            str(result.get("action") or ""),
            str(result.get("id") or result.get("package_id") or ""),
            version=str(result.get("version") or plugin.get("version") or ""),
            state=str(result.get("state") or plugin.get("state") or ""),
            error=str(result.get("error") or ""),
            detail={"ok": bool(result.get("ok")), "problems": list(result.get("problems") or [])},
            actor=actor,
        )

    def _enable_locked(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        self._discover_locked()
        if plugin_id not in self._manifests:
            return self._missing_result_locked(plugin_id, "enable")
        blocking = self._blocking_problems(plugin_id)
        if blocking:
            return {
                "ok": False,
                "action": "enable",
                "id": plugin_id,
                "plugin": self._plugin_entry_locked(plugin_id, set(self._read_enabled_locked())),
                "error": "; ".join(f"[{item.code}] {item.message}" for item in blocking),
                "problems": [problem_dict(item) for item in blocking],
                "order": list(self._order),
                "plugins": self._list_plugins_locked(),
            }
        previous = self._safe_enabled_locked()
        try:
            previous = self._apply_intent_locked(
                lambda current: current if plugin_id in current else [*current, plugin_id]
            )
        except Exception as exc:  # noqa: BLE001 状态持久化失败转结构化结果
            return self._state_failure_locked("enable", plugin_id, exc, previous)
        payload = self.sync(actor=actor)
        result = self._operation_result_locked("enable", plugin_id, payload)
        plugin = result["plugin"]
        if not (plugin and plugin["enabled"]):
            self._rollback_state_locked(plugin_id, previous)
            if not result["error"] and plugin:
                result["error"] = plugin["error"]
            result["ok"] = False
        elif not result["ok"]:
            # on_activate 等旁路回调失败只记错误，不回滚已启用的插件状态
            result["ok"] = True
        return result

    def enable(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        """启用插件：校验存在与依赖 → 持久化启用意图 → 同步加载（失败回滚状态文件）。"""

        with self._lock:
            try:
                with control_plane_lock(owner=f"enable:{plugin_id}"):
                    result = self._enable_locked(plugin_id, actor=actor)
            except ControlPlaneBusyError as exc:
                result = self._control_busy_result_locked("enable", plugin_id, exc)
        self._audit_operation(result, actor=actor)
        return result

    def _disable_locked(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        self._discover_locked()
        if plugin_id not in self._manifests and self._manager.get(plugin_id) is None:
            return self._missing_result_locked(plugin_id, "disable")
        previous = self._safe_enabled_locked()
        try:
            previous = self._apply_intent_locked(lambda current: [item for item in current if item != plugin_id])
        except Exception as exc:  # noqa: BLE001 状态持久化失败转结构化结果
            return self._state_failure_locked("disable", plugin_id, exc, previous)
        payload = self.sync(actor=actor)
        result = self._operation_result_locked("disable", plugin_id, payload)
        plugin = result["plugin"]
        if plugin is not None and plugin["enabled"]:
            self._rollback_state_locked(plugin_id, previous)
            result["ok"] = False
            result["error"] = result["error"] or "禁用未生效"
        elif result["error"]:
            result["ok"] = False
        if result["ok"] and self.state_backend == BACKEND_DB:
            try:
                reset_activation(plugin_id)
            except Exception as exc:  # noqa: BLE001 清理激活标记失败仅告警
                logger.warning("清理插件激活标记失败：package=%s error=%s", plugin_id, exc)
        return result

    def disable(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        """禁用插件：持久化移除启用意图并停用 / 卸载（失败回滚状态文件）。"""

        with self._lock:
            try:
                with control_plane_lock(owner=f"disable:{plugin_id}"):
                    result = self._disable_locked(plugin_id, actor=actor)
            except ControlPlaneBusyError as exc:
                result = self._control_busy_result_locked("disable", plugin_id, exc)
        self._audit_operation(result, actor=actor)
        return result

    def _reload_locked(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        self._discover_locked()
        if plugin_id not in self._manifests and self._manager.get(plugin_id) is None:
            return self._missing_result_locked(plugin_id, "reload")
        if self._manager.get(plugin_id) is None:
            self.sync(actor=actor)
        if self._manager.get(plugin_id) is None:
            return self._missing_result_locked(plugin_id, "reload")
        integrity_problems = self._reload_integrity_problems_locked(plugin_id)
        if integrity_problems:
            return self._reload_problem_result_locked(plugin_id, integrity_problems)
        self._clear_activation_retry_state(plugin_id)  # type: ignore[attr-defined]
        try:
            status = self._manager.reload(plugin_id, **with_actor(actor))
        except Exception as exc:  # noqa: BLE001 重载失败转结构化结果（旧状态由管理器回滚）
            problem = safe_problem(plugin_id, exc)
            return self._reload_problem_result_locked(plugin_id, [problem])
        request_package_reload(plugin_id)
        plugin = self._plugin_entry_locked(plugin_id, set(self._read_enabled_locked()))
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

    def reload(self, plugin_id: str, *, actor: Any = None) -> dict[str, Any]:
        """热重载插件（未注册时先按磁盘清单同步注册，未启用则仅校验 / 刷新描述符）。"""

        with self._lock:
            try:
                with control_plane_lock(owner=f"reload:{plugin_id}"):
                    result = self._reload_locked(plugin_id, actor=actor)
            except ControlPlaneBusyError as exc:
                result = self._control_busy_result_locked("reload", plugin_id, exc)
        self._audit_operation(result, actor=actor)
        return result
