#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件激活回调 mixin：``on_activate`` / ``on_deactivate`` 单写、进程内跟踪与权限失败收敛.
DB 后端以租约申领（owner + TTL）单写，成功后 ``commit_activation`` 才推进 ``activated_generation``；
文件后端保持单进程语义；激活 / 停用回调失败隔离，权限代次重载失败立即 fail-closed。
"""

from __future__ import annotations

import math
import os
import secrets
import socket
import time
from typing import TYPE_CHECKING, Any

from common.core.plugin.lifecycle import PluginState
from common.core.plugin.lifecycle_port import LifecycleHostPort
from common.utils import get_logger
from devtools.services.plugin_control_plane import (
    _CONTROL_ROW_PK,
    _django_ready,
    claim_activation_state,
    record_lifecycle_event,
)
from devtools.services.plugin_runtime_store import BACKEND_DB, safe_problem

logger = get_logger(__name__)

_CLAIM_TTL_ENV = "XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS"
_DEFAULT_CLAIM_TTL_SECONDS = 120.0
_PROCESS_OWNER = f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(4)}"[:128]


def _claim_now() -> Any:
    from datetime import UTC

    from django.utils import timezone

    now = timezone.now()
    return now.replace(tzinfo=UTC) if timezone.is_naive(now) else now.astimezone(UTC)


def _parse_claim_ttl(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def activation_claim_window(ttl_seconds: float | None = None) -> tuple[Any, float]:
    """返回 ``(当前 UTC 时间, 租约 TTL 秒)``；显式 TTL 优先，非法环境变量回落默认值."""
    now = _claim_now()
    explicit = _parse_claim_ttl(ttl_seconds) if ttl_seconds is not None else None
    if explicit is not None and explicit >= 0:
        return now, explicit
    env_value = _parse_claim_ttl(os.environ.get(_CLAIM_TTL_ENV, ""))
    return now, env_value if env_value is not None and env_value > 0 else _DEFAULT_CLAIM_TTL_SECONDS


def activation_claim_is_active(row: Any, generation: int, now: Any, ttl_seconds: float) -> bool:
    """状态行上是否存在未过期的同代次或更高代次活跃申领。"""
    claim_at = getattr(row, "activation_claim_at", None)
    if int(getattr(row, "activation_claim_generation", -1)) < int(generation) or claim_at is None:
        return False
    if now.tzinfo is not None and claim_at.tzinfo is None:
        claim_at = claim_at.replace(tzinfo=now.tzinfo)
    elif now.tzinfo is None and claim_at.tzinfo is not None:
        now = now.replace(tzinfo=claim_at.tzinfo)
    return bool(float(ttl_seconds) > 0 and (now - claim_at).total_seconds() < float(ttl_seconds))


def _claim_update(
    package_text: str,
    generation: int,
    owner: str,
    extra_filters: dict[str, Any] | None = None,
    extra_values: dict[str, Any] | None = None,
) -> bool:
    from devtools.models import RuntimePluginState

    filters: dict[str, Any] = {"package_id": package_text, "activation_claim_generation": int(generation)}
    owner_text = str(owner or "").strip()[:128]
    if owner_text:
        filters["activation_claim_owner"] = owner_text
    filters.update(extra_filters or {})
    values: dict[str, Any] = {
        "activation_claim_generation": -1,
        "activation_claim_owner": "",
        "activation_claim_at": None,
        "updated_at": _claim_now(),
        **(extra_values or {}),
    }
    return int(RuntimePluginState.objects.filter(**filters).update(**values)) > 0


def commit_activation(package_id: str, generation: int, *, owner: str = "") -> bool:
    """条件提交激活成功：仅当本 owner 仍持有该代次申领时推进 ``activated_generation``."""
    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        target = int(generation)
        return _claim_update(
            package_text, target, owner, {"activated_generation__lt": target}, {"activated_generation": target}
        )
    except Exception as exc:  # noqa: BLE001 提交失败仅告警（调用方按失败处理）
        logger.warning("提交插件激活申领失败：package=%s error=%s", package_text, str(exc))
        return False


def rollback_activation_claim(package_id: str, generation: int, previous: int = -1, *, owner: str = "") -> bool:
    """激活失败时条件释放申领（不改 ``activated_generation``；``previous`` 仅兼容旧签名）."""
    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        return _claim_update(package_text, int(generation), owner)
    except Exception as exc:  # noqa: BLE001 回滚失败仅告警
        logger.warning("回滚插件激活申领失败：package=%s error=%s", package_text, str(exc))
        return False


def reset_activation(package_id: str) -> bool:
    """清除激活标记与申领租约（停用 / 清理时调用，允许再次启用后重新激活）."""
    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from devtools.models import RuntimePluginState

        updated = RuntimePluginState.objects.filter(package_id=package_text).update(
            activated_generation=-1,
            activation_claim_generation=-1,
            activation_claim_owner="",
            activation_claim_at=None,
            updated_at=_claim_now(),
        )
        return int(updated) > 0
    except Exception as exc:  # noqa: BLE001 清除失败仅告警
        logger.warning("清除插件激活标记失败：package=%s error=%s", package_text, str(exc))
        return False


def bump_control_generation(package_id: str = "") -> int | None:
    """递增控制面全局代次并同步该包安装记录与状态行代次（失败仅告警返回 ``None``）.

    运行态进程在下一次 ``sync()`` 检测到代次变化后重载受影响插件；
    授权变化走 :func:`bump_permission_generation`，不触发此代次。
    """

    if not _django_ready():
        return None
    try:
        from django.db import transaction
        from django.utils import timezone

        from devtools.models import PackageInstallation, RuntimePluginControl, RuntimePluginState

        package_text = str(package_id or "").strip()
        now = timezone.now()
        with transaction.atomic():
            control, _created = RuntimePluginControl.objects.select_for_update().get_or_create(pk=_CONTROL_ROW_PK)
            generation = int(control.generation) + 1
            control.generation = generation
            control.save(update_fields=["generation", "updated_at"])
            if package_text:
                PackageInstallation.objects.filter(package_id=package_text).update(
                    generation=generation,
                    updated_at=now,
                )
                RuntimePluginState.objects.filter(package_id=package_text).update(
                    generation=generation,
                    updated_at=now,
                )
            return generation
    except Exception as exc:  # noqa: BLE001 代次推进失败不阻断授权写成功
        logger.warning("递增插件控制面代次失败（已忽略）：package=%s error=%s", package_id, str(exc))
        return None


def bump_permission_generation(package_id: str = "", *, raise_on_error: bool = False) -> int | None:
    """递增控制面权限代次并标记受影响包（不触碰激活代次，不触发 ``on_activate``）.

    ``RuntimePluginControl.permission_generation`` 单调递增并写入该包的
    ``RuntimePluginState.permission_generation`` 与 ``PackageInstallation.permission_generation``；
    宿主的 ``sync()`` 据此只热重载受影响包。``raise_on_error=True`` 供授权事务使用：
    失败时抛出以回滚同一事务中的授权写入与事件。
    """

    if not _django_ready():
        if raise_on_error:
            raise RuntimeError("Django 控制面未就绪，无法提升权限代次")
        return None
    try:
        from django.db import transaction
        from django.utils import timezone

        from devtools.models import PackageInstallation, RuntimePluginControl, RuntimePluginState

        package_text = str(package_id or "").strip()
        now = timezone.now()
        with transaction.atomic():
            control, _created = RuntimePluginControl.objects.select_for_update().get_or_create(pk=_CONTROL_ROW_PK)
            permission_generation = int(control.permission_generation) + 1
            control.permission_generation = permission_generation
            control.save(update_fields=["permission_generation", "updated_at"])
            if package_text:
                PackageInstallation.objects.filter(package_id=package_text).update(
                    permission_generation=permission_generation,
                    updated_at=now,
                )
                RuntimePluginState.objects.filter(package_id=package_text).update(
                    permission_generation=permission_generation,
                    updated_at=now,
                )
            return permission_generation
    except Exception as exc:  # noqa: BLE001
        if raise_on_error:
            raise
        logger.warning("提升插件权限代次失败（已忽略）：package=%s error=%s", package_id, str(exc))
        return None


def _release_activation_claim(package_id: str, generation: int, previous: int = -1, *, owner: str = "") -> bool:
    """释放激活申领；返回 ``False`` 仅表示数据库异常（无匹配租约视为已释放）."""

    package_text = str(package_id or "").strip()
    if not package_text or not _django_ready():
        return False
    try:
        from devtools.models import RuntimePluginState

        filters: dict[str, Any] = {"package_id": package_text, "activation_claim_generation": int(generation)}
        owner_text = str(owner or "").strip()[:128]
        if owner_text:
            filters["activation_claim_owner"] = owner_text
        RuntimePluginState.objects.filter(**filters).update(
            activation_claim_generation=-1,
            activation_claim_owner="",
            activation_claim_at=None,
            updated_at=_claim_now(),
        )
        return True
    except Exception as exc:  # noqa: BLE001 释放失败仅告警，由调用方保留待重试状态
        logger.warning("释放插件激活申领失败：package=%s error=%s", package_text, str(exc))
        return False


class RuntimeActivationMixin:
    """宿主激活回调 mixin（依赖宿主已初始化 ``_manager`` / ``state_backend`` 等属性）。"""

    _manager: Any
    state_backend: str
    _activated_ids: set[str]
    _activation_checked: dict[str, int]
    _sync_problems: list[Any]
    _activation_failures: dict[tuple[str, int], tuple[int, float]]
    _pending_activation_rollbacks: dict[tuple[str, int], int]
    _applied_permission_generations: dict[str, int]

    if TYPE_CHECKING:

        def _deactivate_locked(self, package_id: str) -> None: ...

        def _record_watch_failure(self, message: str) -> None: ...

    def _clear_activation_retry_state(self, package_id: str) -> None:
        for key in [item for item in self._activation_failures if item[0] == package_id]:
            self._activation_failures.pop(key, None)
        for key in [item for item in self._pending_activation_rollbacks if item[0] == package_id]:
            self._pending_activation_rollbacks.pop(key, None)

    def _reset_activation_best_effort(self, package_id: str) -> None:
        """清除 DB 激活标记（文件后端不涉及；异常仅告警）。"""

        if self.state_backend != BACKEND_DB:
            return
        try:
            reset_activation(package_id)
        except Exception as exc:  # noqa: BLE001 清理激活标记失败仅告警
            logger.warning("清理插件激活标记失败：package=%s error=%s", package_id, str(exc))

    def _release_activation_locked(self, package_id: str) -> None:
        """执行插件 ``on_deactivate`` 并移除进程内激活标记（异常隔离）。"""

        self._activation_checked.pop(package_id, None)
        self._clear_activation_retry_state(package_id)
        if package_id in self._activated_ids:
            self._activated_ids.discard(package_id)
            try:
                self._manager.deactivate(package_id)
            except Exception as exc:  # noqa: BLE001 停用回调异常隔离，不影响后续停用流程
                logger.warning("执行插件 on_deactivate 失败（已忽略）：package=%s error=%s", package_id, str(exc))
        self._reset_activation_best_effort(package_id)

    def _record_activation_event(self, package_id: str, generation: int, *, ok: bool, error: str) -> None:
        record_lifecycle_event(
            package_id,
            "activate",
            to_state="enabled",
            payload={"generation": generation, "ok": ok, "error": error},
        )

    def _revoke_security_context_best_effort(self, package_id: str) -> bool:
        """停用失败时兜底清空运行中安全上下文权限，避免旧授权继续生效。"""

        try:
            record = LifecycleHostPort(self._manager).get_record(package_id)
            context = getattr(record, "context", None)
            security = getattr(context, "security_context", None)
            permissions = getattr(security, "permissions", None)
            if context is None or security is None or permissions == frozenset():
                return False
            from common.core.plugin.permissions import PluginSecurityContext

            metadata = {**dict(getattr(security, "metadata", {}) or {}), "granted_permissions": [], "revoked": True}
            context.security_context = PluginSecurityContext(
                package_id=str(getattr(security, "package_id", "") or package_id),
                permissions=frozenset(),
                trust_level=str(getattr(security, "trust_level", "unverified")),
                mode=str(getattr(security, "mode", "inprocess")),
                metadata=metadata,
            )
            return True
        except Exception as exc:  # noqa: BLE001 兜底撤销失败仅告警
            logger.warning("撤销插件运行上下文权限失败：package=%s error=%s", package_id, str(exc))
            return False

    def _handle_sync_failure_locked(
        self,
        package_id: str,
        exc: BaseException,
        *,
        permission_dirty: bool,
        was_enabled: bool,
        permission_generation: int,
        failed: list[str],
    ) -> None:
        """单插件同步异常隔离：权限变更期间失败则 fail-closed 并不推进已应用代次。"""

        logger.warning("运行时插件同步失败（已隔离）：package=%s error=%s", package_id, str(exc))
        self._sync_problems.append(safe_problem(package_id, exc))
        self._record_watch_failure(f"sync {package_id}: {exc}")
        status = self._manager.get(package_id)
        still_enabled = status is not None and status.state is PluginState.ENABLED
        if permission_dirty and (was_enabled or still_enabled):
            self._fail_close_permission_locked(package_id)
            failed.append(package_id)
        elif not (permission_dirty and was_enabled):
            self._applied_permission_generations[package_id] = permission_generation

    def _fail_close_permission_locked(self, package_id: str) -> None:
        """权限变更后重载 / 同步失败时立即停用并卸载，避免旧安全上下文继续生效。"""

        try:
            self._deactivate_locked(package_id)
        except Exception as exc:  # noqa: BLE001 停用失败隔离，继续其余插件
            logger.warning("权限变化后停用插件失败：package=%s error=%s", package_id, str(exc))
            self._record_watch_failure(f"deactivate {package_id}: {exc}")
            if self._revoke_security_context_best_effort(package_id):
                self._record_watch_failure(f"revoke-context {package_id}: 已清空运行中权限上下文")

    def _deactivate_permission_denial_locked(self, package_id: str) -> None:
        """权限变化重载被执行门禁拒绝后停用插件，并把失败态落在管理器中以便观测."""

        try:
            self._deactivate_locked(package_id)
            status = self._manager.get(package_id)
            if status is not None and status.state is PluginState.DISCOVERED:
                try:
                    # 走一次受门禁保护的加载（必被拒绝），让管理器把状态从 discovered 置为 failed。
                    self._manager.load(package_id)
                except Exception:  # noqa: BLE001 预期拒绝；错误由调用方记录
                    pass
        except Exception as exc:  # noqa: BLE001 停用失败隔离，继续其余插件
            logger.warning("撤销执行授权后停用插件失败：package=%s error=%s", package_id, str(exc))
            self._record_watch_failure(f"deactivate denied {package_id}: {exc}")
            if self._revoke_security_context_best_effort(package_id):
                self._record_watch_failure(f"revoke-context {package_id}: 已清空运行中权限上下文")

    def _handle_permission_reload_failure_locked(
        self, package_id: str, manifest: Any, exc: BaseException, failed: list[str]
    ) -> None:
        """权限代次变化重载失败：记录结构化问题并立即 fail-closed（门禁拒绝或停用卸载）。"""

        logger.warning("权限代次变化后重载插件失败（已隔离）：package=%s error=%s", package_id, str(exc))
        self._sync_problems.append(safe_problem(package_id, exc))
        self._record_watch_failure(f"reload {package_id}: {exc}")
        failed.append(package_id)
        try:
            denied = self._manager.permission_policy.execution_denial(manifest) is not None
        except Exception:  # noqa: BLE001 门禁复核失败按普通重载失败处理
            denied = False
        if denied:
            self._deactivate_permission_denial_locked(package_id)
        else:
            self._fail_close_permission_locked(package_id)

    def _activate_pending_locked(self, pending: list[tuple[str, int]]) -> list[str]:
        """执行本轮待激活列表（单个异常隔离，返回实际激活成功的包列表）。"""

        activated: list[str] = []
        for package_id, activation_generation in pending:
            try:
                if self._activate_plugin_locked(package_id, activation_generation):
                    activated.append(package_id)
            except Exception as exc:  # noqa: BLE001 单个激活失败隔离，不影响已启用状态
                logger.warning("运行时插件激活失败（已隔离）：package=%s error=%s", package_id, str(exc))
                self._sync_problems.append(safe_problem(package_id, exc))
        return activated

    def _schedule_activation_retry(self, key: tuple[str, int], attempts: int) -> None:
        attempts = int(attempts) + 1
        delay = min(2.0 ** (attempts - 2), 30.0) if attempts >= 3 else 0.0
        self._activation_failures[key] = (attempts, time.monotonic() + delay)

    def _commit_db_activation(
        self, package_id: str, generation: int, owner: str, key: tuple[str, int], attempts: int
    ) -> bool:
        if self.state_backend != BACKEND_DB:
            return True
        if commit_activation(package_id, generation, owner=owner):
            return True
        self._record_watch_failure(f"commit activation claim {package_id}")
        logger.warning("提交插件激活申领失败（租约已失效）：package=%s", package_id)
        self._schedule_activation_retry(key, attempts)
        self._activated_ids.discard(package_id)
        self._activation_checked.pop(package_id, None)
        return False

    def _activate_plugin_locked(self, package_id: str, generation: int) -> bool:
        """执行插件 ``on_activate`` 并写结构化事件（DB 后端经申领租约单写）.

        ``activated_generation`` 仅在回调成功且 ``commit_activation`` 成功后推进。
        """
        key = (package_id, generation)
        if self.state_backend == BACKEND_DB:
            if self._activation_checked.get(package_id) == generation:
                return False
        elif package_id in self._activated_ids:
            return False
        pending_previous = self._pending_activation_rollbacks.get(key)
        if pending_previous is not None:
            if not _release_activation_claim(package_id, generation, pending_previous, owner=_PROCESS_OWNER):
                self._record_watch_failure(f"release activation claim {package_id}")
                return False
            self._pending_activation_rollbacks.pop(key, None)
        attempts, retry_at = self._activation_failures.get(key, (0, 0.0))
        if attempts >= 3 and time.monotonic() < retry_at:
            return False
        previous_claim: int | None = None
        if self.state_backend == BACKEND_DB:
            claimed, previous = claim_activation_state(package_id, generation, owner=_PROCESS_OWNER)
            if not claimed:
                self._activated_ids.discard(package_id)
                return False
            previous_claim = previous
        status_before = self._manager.get(package_id)
        previous_error = str(getattr(status_before, "last_error", "") or "")
        has_callback = "on_activate" in tuple(getattr(status_before, "callbacks", ()) or ())
        try:
            ok = bool(self._manager.activate(package_id))
        except BaseException as exc:  # noqa: BLE001 激活回调异常隔离，不影响插件 enabled 状态
            ok = False
            error = str(exc) or type(exc).__name__
        else:
            current = str(getattr(self._manager.get(package_id), "last_error", "") or "")
            error = current if current != previous_error else ""
        if ok and not error:
            if not self._commit_db_activation(package_id, generation, _PROCESS_OWNER, key, attempts):
                return False
            self._activation_failures.pop(key, None)
            self._activated_ids.add(package_id)
            if self.state_backend == BACKEND_DB:
                self._activation_checked[package_id] = generation
            self._record_activation_event(package_id, generation, ok=True, error="")
            return True
        if not ok and not error and not has_callback:
            if not self._commit_db_activation(package_id, generation, _PROCESS_OWNER, key, attempts):
                return False
            self._activation_failures.pop(key, None)
            if self.state_backend == BACKEND_DB:
                self._activation_checked[package_id] = generation
            self._activated_ids.discard(package_id)
            return False
        if not error:
            error = previous_error or "回调 on_activate 执行失败"
        logger.warning("运行时插件激活回调失败（已隔离）：package=%s error=%s", package_id, error)
        self._activated_ids.discard(package_id)
        self._activation_checked.pop(package_id, None)
        self._schedule_activation_retry(key, attempts)
        if self.state_backend == BACKEND_DB and previous_claim is not None:
            if not _release_activation_claim(package_id, generation, previous_claim, owner=_PROCESS_OWNER):
                self._pending_activation_rollbacks[key] = previous_claim
                self._record_watch_failure(f"release activation claim {package_id}")
        self._record_activation_event(package_id, generation, ok=False, error=error)
        return False
