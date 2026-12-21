#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件宿主各职责模块之间的显式内部契约.

各职责模块（原 mixin）共同继承 :class:`RuntimeHostContract`，跨模块调用与共享状态
在此集中声明，取代此前每个模块各自维护的 ``TYPE_CHECKING`` 私有成员桩。
"""

from __future__ import annotations

from typing import Any, Protocol

from common.core.package import PackageManifest, Problem
from devtools.services.plugin_runtime_host_state import HostState


class RuntimeHostContract(Protocol):
    """运行时插件宿主组合契约（发现 / 激活 / 查询 / 操作 / 归档 / 制品 / 完整性 / 轮询）。"""

    state: HostState

    @property
    def problems(self) -> list[Problem]: ...

    def sync(self, *, actor: Any = None) -> dict[str, Any]: ...

    def reload_changed(self) -> dict[str, Any]: ...

    def is_watching(self) -> bool: ...

    def watch_stats(self) -> dict[str, Any]: ...

    def _discover_locked(self) -> list[PackageManifest]: ...

    def _enabled_ids_locked(self) -> set[str]: ...

    def _list_plugins_locked(self, observation: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...

    def _plugin_entry_locked(
        self,
        package_id: str,
        enabled_ids: set[str],
        integrity_map: dict[str, str] | None = None,
        *,
        observation: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def _blocking_problems(self, package_id: str) -> list[Problem]: ...

    def _deactivate_locked(self, package_id: str, *, actor: Any = None) -> None: ...

    def _sync_plugin_locked(
        self, package_id: str, manifest: PackageManifest, *, enabled: bool, actor: Any = None
    ) -> None: ...

    def _release_activation_locked(self, package_id: str) -> None: ...

    def _reset_activation_best_effort(self, package_id: str) -> None: ...

    def _clear_activation_retry_state(self, package_id: str) -> None: ...

    def _revoke_security_context_best_effort(self, package_id: str) -> bool: ...

    def _fail_close_permission_locked(self, package_id: str) -> None: ...

    def _record_watch_failure(self, message: str) -> None: ...

    def _reload_integrity_problems_locked(self, package_id: str) -> list[Problem]: ...

    def _integrity_reports_locked(self) -> dict[str, Any]: ...

    def _apply_integrity_locked(
        self,
        package_id: str,
        report: Any,
        *,
        enabled: bool = False,
        force_promote: bool = False,
    ) -> bool: ...

    def _promote_if_needed_locked(self, package_id: str, report: Any, *, force: bool = False) -> Any: ...

    def _sync_payload_locked(self, removed: list[str]) -> dict[str, Any]: ...

    def _control_generations_locked(self) -> tuple[int, int] | None: ...

    def _control_plane_readable_locked(self) -> bool: ...

    def _runtime_observation_locked(self, *, detailed: bool = False) -> dict[str, Any]: ...

    def _observed_entry(
        self,
        package_id: str,
        status: Any,
        *,
        active: bool,
        sandbox_mode: str,
        observation: dict[str, Any],
    ) -> dict[str, Any]: ...

    def _ensure_remote_artifacts_locked(self) -> None: ...

    def _cleanup_removed_plugin_artifacts_locked(self, package_id: str) -> None: ...

    def _activate_pending_locked(self, pending: list[tuple[str, int]]) -> list[str]: ...

    def _handle_sync_failure_locked(
        self,
        package_id: str,
        exc: BaseException,
        *,
        permission_dirty: bool,
        was_enabled: bool,
        permission_generation: int,
        failed: list[str],
    ) -> None: ...

    def _handle_permission_reload_failure_locked(
        self,
        package_id: str,
        manifest: Any,
        exc: BaseException,
        failed: list[str],
    ) -> None: ...
