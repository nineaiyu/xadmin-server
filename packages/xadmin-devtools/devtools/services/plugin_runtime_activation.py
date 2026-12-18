#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件激活回调 mixin：``on_activate`` / ``on_deactivate`` 单写与进程内跟踪.

- DB 状态后端：通过 ``claim_activation(package_id, generation)`` 在行锁事务内保证同一
  代次仅一个进程执行 ``on_activate``；非 leader 进程不记为已激活，避免停用时重复执行
  全局副作用 ``on_deactivate``；
- 文件状态后端（单进程 / 开发语义）：本进程内每个启用周期只执行一次激活；
- 激活 / 停用回调失败一律隔离，不改变插件 enabled 状态。
"""

from __future__ import annotations

from typing import Any

from common.utils import get_logger
from devtools.services.plugin_control_plane import (
    _CONTROL_ROW_PK,
    _django_ready,
    claim_activation,
    record_lifecycle_event,
    reset_activation,
)
from devtools.services.plugin_runtime_store import BACKEND_DB

logger = get_logger(__name__)


def bump_control_generation(package_id: str = "") -> int | None:
    """递增控制面全局代次，并同步该包的安装记录与状态行代次（best-effort）.

    在行锁事务内推进 ``RuntimePluginControl.generation``，使运行态进程在下一次
    ``sync()`` 检测到代次变化后重新加载受影响插件（用于启用 / 停用 / 升级后的
    激活重算；授权变化走 :func:`bump_permission_generation`，不触发此代次）。
    数据库不可用或写入失败仅告警并返回 ``None``，不阻断授权主流程。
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


class RuntimeActivationMixin:
    """宿主激活回调 mixin（依赖宿主已初始化 ``_manager`` / ``state_backend`` 等属性）。"""

    _manager: Any
    state_backend: str
    _activated_ids: set[str]
    _activation_checked: dict[str, int]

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
        if package_id not in self._activated_ids:
            return
        self._activated_ids.discard(package_id)
        try:
            self._manager.deactivate(package_id)
        except Exception as exc:  # noqa: BLE001 停用回调异常隔离，不影响后续停用流程
            logger.warning("执行插件 on_deactivate 失败（已忽略）：package=%s error=%s", package_id, str(exc))
        self._reset_activation_best_effort(package_id)

    def _activate_plugin_locked(self, package_id: str, generation: int) -> bool:
        """执行插件 ``on_activate`` 并写结构化事件（DB 后端经 ``claim_activation`` 单写）。"""

        if self.state_backend == BACKEND_DB:
            # 同一代次只向控制面申领一次；非 leader 进程不记录为已激活，
            # 以免停用时重复执行全局副作用 on_deactivate。激活代次变化（如升级）
            # 后必须重新申领，不能用进程内已激活集直接短路。
            if self._activation_checked.get(package_id) == generation:
                return False
            claimed = claim_activation(package_id, generation)
            self._activation_checked[package_id] = generation
            if not claimed:
                self._activated_ids.discard(package_id)
                return False
            self._activated_ids.add(package_id)
        else:
            # 文件后端仅单进程 / 开发场景：本进程内只执行一次激活回调
            if package_id in self._activated_ids:
                return False
            self._activated_ids.add(package_id)
        previous_error = str(getattr(self._manager.get(package_id), "last_error", "") or "")
        try:
            ok = bool(self._manager.activate(package_id))
        except Exception as exc:  # noqa: BLE001 激活回调异常隔离，不影响插件 enabled 状态
            ok = False
            error = str(exc)
        else:
            current = str(getattr(self._manager.get(package_id), "last_error", "") or "")
            error = current if current != previous_error else ""
        if error:
            logger.warning("运行时插件激活回调失败（已隔离）：package=%s error=%s", package_id, error)
        if not ok and not error:
            return False
        record_lifecycle_event(
            package_id,
            "activate",
            to_state="enabled",
            payload={"generation": generation, "ok": bool(ok and not error), "error": error},
        )
        return bool(ok and not error)
