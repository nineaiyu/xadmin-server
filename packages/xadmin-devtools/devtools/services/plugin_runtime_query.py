#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件宿主的只读查询面（列表 / 单插件状态 / 健康快照）."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from common.core.capability import list_capabilities
from common.core.package import PackageManifest, Problem, manifest_to_dict, runtime_requires_restart
from devtools.services.plugin_runtime_integrity import integrity_status_map, local_verify_mode
from devtools.services.plugin_runtime_store import BACKEND_DB, grant_ledger_health, problem_dict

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

    def _plugin_error_details(self, package_id: str, status: Any) -> list[dict[str, str]]:
        """结构化错误分诊：区分 manager 最近错误与 host / 完整性阻断问题."""

        details: list[dict[str, str]] = []
        if status is not None and status.last_error:
            details.append({"source": "manager", "code": "", "message": str(status.last_error)})
        seen: set[tuple[str, str, str]] = set()
        for item in self.problems:
            if item.package != package_id:
                continue
            source = "integrity" if item.code == "XADM-PKG-402" else "host"
            key = (source, item.code, item.message)
            if key in seen:
                continue
            seen.add(key)
            details.append({"source": source, "code": item.code, "message": item.message})
        return details

    def _degraded_snapshot(
        self, *, integrity: dict[str, str] | None = None, observation: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """进程内降级面（授权账本 / 本地完整性 / worker 隔离；恢复后 active 自动回到 False）."""

        try:
            ledger = grant_ledger_health()
        except Exception:  # noqa: BLE001 降级快照读取失败不得阻断只读查询
            ledger = {"active": False, "message": "", "since": "", "failures": 0, "last_success_at": ""}

        statuses = integrity or {}
        try:
            mode = str(local_verify_mode() or "unknown")
        except Exception:  # noqa: BLE001 完整性策略读取异常按 unknown 处理
            mode = "unknown"
        if mode not in {"strict", "warn", "off"}:
            mode = "unknown"
        unavailable = sum(1 for value in statuses.values() if value == "unavailable")
        mismatch = sum(1 for value in statuses.values() if value == "mismatch")
        notes = {
            "warn": "本地完整性策略为 warn（发现问题仍放行）",
            "off": "本地完整性复核已关闭（off）",
            "unknown": "本地完整性策略无法读取（unknown）",
        }
        parts = [notes[mode]] if mode in notes else []
        parts += [f"{unavailable} 个插件完整性状态为 unavailable"] if unavailable else []
        parts += [f"{mismatch} 个插件本地完整性不匹配"] if mismatch else []

        isolation: Any = (observation or {}).get("isolation")
        if not isinstance(isolation, dict):
            isolation = self._worker_isolation_snapshot()
        configured = str(isolation.get("configured") or "unknown")
        effective = str(isolation.get("effective") or "unknown")
        unreachable = configured != "off" and effective == "none"
        if effective == "unknown":
            isolation_message = f"worker 隔离探测失败（configured={configured}, effective=unknown）"
        elif unreachable:
            isolation_message = f"worker 隔离配置为 {configured} 但实际未生效（effective=none）"
        else:
            isolation_message = "worker 隔离已显式关闭（configured=off）" if configured == "off" else ""
        return {
            "permission_ledger": ledger,
            "integrity": {
                "active": bool(parts),
                "mode": mode,
                "unavailable": unavailable,
                "mismatch": mismatch,
                "message": "；".join(parts),
            },
            "worker_isolation": {
                "active": effective == "unknown" or unreachable,
                "configured": configured,
                "effective": effective,
                "available": bool(isolation.get("available")),
                "message": isolation_message,
            },
        }

    def _integrity_status_map_locked(self, package_ids: list[str]) -> dict[str, str]:
        """批量复核本地完整性状态（控制面读取异常按策略可用 unavailable 表示）."""

        try:
            backend = str(getattr(self, "state_backend", "") or "")
            return integrity_status_map(package_ids, self._root, fail_closed=backend != "file")
        except Exception:  # noqa: BLE001 完整性查询异常不得阻断列表 / 健康输出
            return {}

    def _worker_isolation_snapshot(self) -> dict[str, Any]:
        """节点实测 worker 隔离（配置值 / 生效值 / 可执行文件是否可用）。"""

        try:
            from common.core.plugin.lifecycle_worker_env import worker_isolation_status

            status = worker_isolation_status()
        except Exception:  # noqa: BLE001 隔离探测失败按 unknown，不得阻断只读查询
            status = {}
        return {
            "configured": str(status.get("configured") or "unknown"),
            "effective": str(status.get("effective") or "unknown"),
            "available": bool(status.get("available")),
        }

    def _inprocess_opt_in_snapshot(self) -> tuple[str, ...]:
        """管理员逐包 inprocess 授权（读取失败按无授权处理）。"""

        try:
            from devtools.services.plugin_inprocess_opt_in import inprocess_opt_in_ids

            return tuple(sorted(str(item) for item in inprocess_opt_in_ids()))
        except Exception:  # noqa: BLE001 授权账本不可用按未授权保守处理
            return ()

    def _runtime_observation_locked(self, *, detailed: bool = False) -> dict[str, Any]:
        """查询一次共享的节点观察面（实际代次 / 隔离；detailed 才读控制面代次与 inprocess 授权）。

        列表 / 详情保持单查询路径：不额外读取控制面代次与授权账本，generation.desired
        以 ``None`` 表示未探测；健康检查使用 detailed 输出完整 desired / actual。
        """

        applied_generation = int(getattr(self, "applied_generation", 0) or 0)
        desired_generation: int | None = None
        inprocess_opt_in: tuple[str, ...] = ()
        if detailed:
            if getattr(self, "state_backend", "") == BACKEND_DB:
                try:
                    from devtools.services.plugin_runtime_control import db_generation

                    desired_generation = int(db_generation() or 0)
                except Exception:  # noqa: BLE001 控制面代次不可读时按已应用代次，不伪造漂移
                    desired_generation = applied_generation
            else:
                desired_generation = applied_generation
            inprocess_opt_in = self._inprocess_opt_in_snapshot()
        return {
            "applied_generation": applied_generation,
            "desired_generation": desired_generation,
            "isolation": self._worker_isolation_snapshot(),
            "inprocess_opt_in": inprocess_opt_in,
        }

    @staticmethod
    def _sandbox_mode(status: Any, manifest: PackageManifest | None) -> str:
        """实际运行的沙箱模式（优先 manager 状态，其次清单声明）。"""

        mode = str(getattr(status, "mode", "") or "").strip().lower() if status is not None else ""
        if not mode and manifest is not None:
            mode = str(getattr(manifest.sandbox, "mode", "") or "").strip().lower()
        return mode or "inprocess"

    def _observed_entry(
        self,
        package_id: str,
        status: Any,
        *,
        active: bool,
        sandbox_mode: str,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        """单插件 observed 事实：实际激活 / 代次 / 生效隔离后端 / 最近错误。"""

        isolation = observation["isolation"]
        if not active:
            effective_backend = "inactive"
        elif sandbox_mode == "subprocess":
            effective_backend = str(isolation.get("effective") or "unknown")
        elif sandbox_mode == "inprocess":
            effective_backend = "inprocess"
        else:
            effective_backend = "unknown"
        applied = int(observation["applied_generation"])
        desired = observation["desired_generation"]
        desired_value = int(desired) if desired is not None else None
        return {
            "active": active,
            "generation": {
                "applied": applied,
                "desired": desired_value,
                "in_sync": (applied == desired_value) if desired_value is not None else None,
            },
            "sandbox_mode": sandbox_mode,
            "effective_backend": effective_backend,
            "worker_isolation": dict(isolation),
            "inprocess_opt_in": package_id in observation["inprocess_opt_in"],
            "last_error": str(status.last_error) if status is not None else "",
        }

    @staticmethod
    def _activation_drift(desired: bool, active: bool, status: Any) -> dict[str, Any]:
        """desired 与实际激活的差异及原因（一致时 reason 为空）。"""

        if desired == active:
            return {"mismatch": False, "reason": ""}
        if desired and not active:
            if status is None:
                return {"mismatch": True, "reason": "desired enabled 但节点没有 manager 状态（未激活）"}
            detail = f"; last_error={status.last_error}" if status.last_error else ""
            return {"mismatch": True, "reason": f"desired enabled 但实际状态为 {status.state}{detail}"}
        return {"mismatch": True, "reason": "desired disabled 但运行时仍为 enabled（待同步）"}

    def _plugin_entry_locked(
        self,
        package_id: str,
        enabled_ids: set[str],
        integrity_map: dict[str, str] | None = None,
        *,
        observation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        manifest = self._manifests.get(package_id)
        status = self._manager.get(package_id)
        desired = package_id in enabled_ids
        if status is not None:
            state = str(status.state)
            active = state == "enabled"
        else:
            active = False
            state = "pending" if desired else "discovered"
        path = str(manifest.root) if manifest is not None else (status.path if status is not None else "")
        version = manifest.version if manifest is not None else (status.version if status is not None else "")
        # requires_restart：清单显式声明需重启，或包带 Django-app 形态（backend.apps 非空）——
        # 模型 / 迁移 / 种子需宿主重启装配，不能只靠 runtime 热重载。
        requires_restart = runtime_requires_restart(manifest) if manifest is not None else False
        observation = observation or self._runtime_observation_locked()
        sandbox_mode = self._sandbox_mode(status, manifest)
        return {
            "id": package_id,
            "version": version,
            "state": state,
            "enabled": active,
            "active": active,
            "desired_enabled": desired,
            "available": manifest is not None,
            "runtime_capabilities": list(manifest.runtime.capabilities) if manifest is not None else [],
            "requires_restart": requires_restart,
            "path": path,
            "error": self._plugin_error(package_id, status),
            "error_details": self._plugin_error_details(package_id, status),
            "integrity": (integrity_map or {}).get(package_id, "skipped"),
            "observed": self._observed_entry(
                package_id,
                status,
                active=active,
                sandbox_mode=sandbox_mode,
                observation=observation,
            ),
            "drift": self._activation_drift(desired, active, status),
        }

    def _invalid_entry_locked(self, package_id: str, observation: dict[str, Any] | None = None) -> dict[str, Any]:
        errors = [item for item in self._manifest_errors if item.package == package_id]
        message = "; ".join(f"[{item.code}] {item.message}" for item in errors)
        details = [{"source": "host", "code": item.code, "message": item.message} for item in errors]
        path = errors[0].path if errors and errors[0].path else ""
        observation = observation or self._runtime_observation_locked()
        observed = self._observed_entry(
            package_id,
            None,
            active=False,
            sandbox_mode="",
            observation=observation,
        )
        observed["last_error"] = message
        return {
            "id": package_id,
            "version": "",
            "state": "invalid",
            "enabled": False,
            "active": False,
            "desired_enabled": False,
            "available": False,
            "runtime_capabilities": [],
            "requires_restart": False,
            "path": path,
            "error": message,
            "error_details": details,
            "integrity": "skipped",
            "observed": observed,
            "drift": {"mismatch": False, "reason": ""},
        }

    def _list_plugins_locked(self, observation: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        enabled_ids = self._enabled_ids_locked()
        observation = observation or self._runtime_observation_locked()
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
        entries = [
            self._plugin_entry_locked(package_id, enabled_ids, integrity_map, observation=observation)
            for package_id in ids
        ]
        entries.extend(self._invalid_entry_locked(package_id, observation) for package_id in invalid_ids)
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
                    "error_details": [{"source": "host", "code": problem.code, "message": problem.message}],
                    "problems": [problem_dict(problem)],
                    "degraded": self._degraded_snapshot(),
                }
            observation = self._runtime_observation_locked()
            integrity_map = self._integrity_status_map_locked([plugin_id])
            entry = self._plugin_entry_locked(
                plugin_id,
                self._enabled_ids_locked(),
                integrity_map,
                observation=observation,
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
                "active": entry["active"],
                "desired_enabled": entry["desired_enabled"],
                "available": entry["available"],
                "runtime_capabilities": entry["runtime_capabilities"],
                "requires_restart": entry["requires_restart"],
                "integrity": entry["integrity"],
                "error": entry["error"],
                "error_details": entry["error_details"],
                "observed": entry["observed"],
                "drift": entry["drift"],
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
                "degraded": self._degraded_snapshot(integrity=integrity_map, observation=observation),
            }

    def health(self) -> dict[str, Any]:
        """宿主健康快照：插件计数 / 顺序 / 错误 / 轮询状态与统计 / 管理器健康。"""

        with self._lock:
            self._discover_locked()
            observation = self._runtime_observation_locked(detailed=True)
            plugins = self._list_plugins_locked(observation)
            problems = self.problems
            applied_generation = int(observation["applied_generation"])
            desired_generation = int(observation["desired_generation"])
            isolation = observation["isolation"]
            counts = {
                "total": len(plugins),
                "available": sum(1 for item in plugins if item["available"]),
                "enabled": sum(1 for item in plugins if item["enabled"]),
                "errors": sum(1 for item in plugins if item["error"]),
            }
            drifts = [
                {
                    "id": item["id"],
                    "state": item["state"],
                    "desired_enabled": item["desired_enabled"],
                    "active": item["active"],
                    "reason": item["drift"]["reason"],
                }
                for item in plugins
                if item["drift"]["mismatch"]
            ]
            integrity = {
                item["id"]: str(item.get("integrity") or "skipped") for item in plugins if item["state"] != "invalid"
            }
            degraded = self._degraded_snapshot(integrity=integrity, observation=observation)
            return {
                "ok": not problems and counts["errors"] == 0,
                "degraded": degraded,
                "root": str(self._root),
                "watching": self.is_watching(),
                "watcher": self.watch_stats(),
                "order": list(self._order),
                "counts": counts,
                "desired": {
                    "enabled": sum(1 for item in plugins if item["desired_enabled"]),
                    "generation": desired_generation,
                },
                "actual": {
                    "active": sum(1 for item in plugins if item["active"]),
                    "generation": applied_generation,
                },
                "drift": drifts,
                "observed": {
                    "applied_generation": applied_generation,
                    "desired_generation": desired_generation,
                    "generation_in_sync": applied_generation == desired_generation,
                    "effective_backend": str(isolation.get("effective") or "unknown"),
                    "worker_isolation": dict(isolation),
                    "inprocess_opt_in": list(observation["inprocess_opt_in"]),
                },
                "plugins": plugins,
                "error_details": [
                    {"package": item["id"], **detail} for item in plugins for detail in item.get("error_details", [])
                ],
                "problems": [problem_dict(item) for item in problems],
                "manager": self._manager.health(),
            }
