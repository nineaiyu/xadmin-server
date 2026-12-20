#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件激活申领与代次推进（租约单写 / 提交 / 回滚 / 权限代次）.

从 ``plugin_runtime_activation`` 拆出的控制面辅助：``commit_activation`` 只在 owner 仍持有
该代次申领时推进 ``activated_generation``；``bump_*_generation`` 推进控制面代次并同步
安装记录 / 状态行；``plugin_runtime_activation`` 再导出保持既有导入路径。
"""

from __future__ import annotations

import math
import os
import secrets
import socket
from typing import Any

from common.utils import get_logger
from devtools.services.plugin_control_plane import (
    _CONTROL_ROW_PK,
    _django_ready,
)
from devtools.services.plugin_control_plane import (
    record_lifecycle_event as record_lifecycle_event,
)

logger = get_logger(__name__)

_CLAIM_TTL_ENV = "XADMIN_PLUGIN_ACTIVATION_CLAIM_TTL_SECONDS"
_DEFAULT_CLAIM_TTL_SECONDS = 120.0
#: 激活回调持续失败的最大尝试次数（达到后暂停自动重试，需 reload / 重新启用重置）
MAX_ACTIVATION_ATTEMPTS = 5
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
