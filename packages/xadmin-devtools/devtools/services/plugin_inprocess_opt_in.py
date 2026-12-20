#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""第三方插件进程内执行（inprocess）的逐包管理员授权（DB 事件账本 + 审计）.

签名可信（verified）只说明来源与完整性，不授予「在宿主进程内执行」的权限。第三方包
默认只能走 subprocess 沙箱；管理员可用
``python manage.py xadmin package inprocess-opt-in <package_id> --actor ... --reason ...``
逐包显式授权，``inprocess-opt-out`` 撤销。当前状态物化在 ``RuntimeInprocessOptIn`` 表
（逐包唯一行），授权 / 撤销同时写一条 ``PackageLifecycleEvent`` 作为历史审计记录；
事件表可按保留期清理而不影响授权状态。
"""

from __future__ import annotations

from typing import Any

from common.utils import get_logger
from devtools.services.plugin_control_plane import record_lifecycle_event

logger = get_logger(__name__)

#: 管理员逐包授权 inprocess 的事件动作
INPROCESS_OPT_IN_ACTION = "inprocess_opt_in"
#: 管理员撤销 inprocess 授权的事件动作
INPROCESS_OPT_IN_REVOKE_ACTION = "inprocess_opt_in_revoked"
_OPT_IN_ACTIONS = (INPROCESS_OPT_IN_ACTION, INPROCESS_OPT_IN_REVOKE_ACTION)
#: 进程内缓存：``(权限代次, 授权包 id 集合)``；代次变化后失效
_OPT_IN_CACHE: tuple[int, frozenset[str]] | None = None


def reset_inprocess_opt_in_cache() -> None:
    """清空进程内授权集合缓存（测试 / 代次外显式刷新用）。"""

    global _OPT_IN_CACHE
    _OPT_IN_CACHE = None


def _event_derived_opt_in_ids() -> frozenset[str]:
    """兼容路径：物化表不可用时从授权 / 撤销事件推导当前状态（历史回填口径一致）."""

    from devtools.models import PackageLifecycleEvent

    rows = (
        PackageLifecycleEvent.objects.filter(action__in=_OPT_IN_ACTIONS)
        .order_by("created_at", "id")
        .values_list("package_id", "action")
    )
    state: dict[str, bool] = {}
    for package_id, action in rows:
        state[str(package_id)] = action == INPROCESS_OPT_IN_ACTION
    return frozenset(package_id for package_id, enabled in state.items() if enabled)


def inprocess_opt_in_ids() -> frozenset[str]:
    """当前处于 inprocess 管理员授权状态的包 id 集合（从物化表读取，兼容历史回填）.

    按控制面权限代次缓存：同一代次内重复调用复用结果（避免逐包判断时反复读表），
    代次变化（授权 / 撤销）后自动刷新。
    """

    global _OPT_IN_CACHE
    try:
        from devtools.models import RuntimeInprocessOptIn, RuntimePluginControl

        generation_row = (
            RuntimePluginControl.objects.filter(pk=1).values_list("permission_generation", flat=True).first()
        )
        generation = int(generation_row or 0)
        if _OPT_IN_CACHE is not None and _OPT_IN_CACHE[0] == generation:
            return _OPT_IN_CACHE[1]
        try:
            ids = frozenset(
                str(package_id)
                for package_id in RuntimeInprocessOptIn.objects.filter(enabled=True).values_list(
                    "package_id", flat=True
                )
            )
        except Exception as exc:  # noqa: BLE001 物化表不可用时回退事件推导
            logger.debug("读取 inprocess 授权物化表失败，回退事件推导：%s", exc)
            ids = _event_derived_opt_in_ids()
        _OPT_IN_CACHE = (generation, ids)
        return ids
    except Exception as exc:  # noqa: BLE001 读取失败按未授权处理（保守拒绝）
        logger.debug("读取 inprocess 管理员授权失败（按未授权处理）：%s", exc)
        return frozenset()


def is_inprocess_opted_in(package_id: str) -> bool:
    """该包是否被管理员显式授权在宿主进程内执行."""

    package_id = str(package_id or "").strip()
    return bool(package_id) and package_id in inprocess_opt_in_ids()


def inprocess_opt_in_events(package_id: str = "") -> list[dict[str, Any]]:
    """inprocess 授权/撤销审计记录（按时间正序，供 CLI 展示）."""

    try:
        from devtools.models import PackageLifecycleEvent

        queryset = PackageLifecycleEvent.objects.filter(action__in=_OPT_IN_ACTIONS)
        if package_id:
            queryset = queryset.filter(package_id=package_id)
        rows = queryset.order_by("created_at", "id").values("package_id", "action", "actor", "payload", "created_at")
        return [
            {
                "package_id": str(row["package_id"]),
                "action": str(row["action"]),
                "actor": str(row["actor"] or ""),
                "reason": str((row["payload"] or {}).get("reason") or ""),
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
            }
            for row in rows
        ]
    except Exception as exc:  # noqa: BLE001 审计读取失败返回空列表（不影响加载判定）
        logger.debug("读取 inprocess 授权记录失败：%s", exc)
        return []


def grant_inprocess_opt_in(package_id: str, *, actor: str = "", reason: str = "") -> bool:
    """写入一条 inprocess 授权事件（同时即审计记录）；写入失败抛异常由调用方转结构化失败."""

    return _record_opt_in_transition(package_id, INPROCESS_OPT_IN_ACTION, actor=actor, reason=reason)


def revoke_inprocess_opt_in(package_id: str, *, actor: str = "", reason: str = "") -> bool:
    """写入一条 inprocess 撤销事件；最新事件生效后该包回到「仅 subprocess」."""

    return _record_opt_in_transition(package_id, INPROCESS_OPT_IN_REVOKE_ACTION, actor=actor, reason=reason)


def _record_opt_in_transition(package_id: str, action: str, *, actor: str, reason: str) -> bool:
    """在同一事务中推进权限代次并写授权 / 撤销事件；任一写入失败整体回滚."""

    from django.db import transaction

    from devtools.services.plugin_runtime_activation import bump_permission_generation

    package_text = str(package_id or "").strip()
    with transaction.atomic():
        from devtools.models import RuntimeInprocessOptIn

        generation = bump_permission_generation(package_text, raise_on_error=True)
        if generation is None:
            raise RuntimeError("递增插件权限代次失败")
        RuntimeInprocessOptIn.objects.update_or_create(
            package_id=package_text,
            defaults={
                "enabled": action == INPROCESS_OPT_IN_ACTION,
                "actor": str(actor or "")[:128],
                "reason": str(reason or ""),
            },
        )
        recorded = record_lifecycle_event(
            package_text,
            action,
            actor=actor,
            payload={
                "reason": str(reason or ""),
                "generation": generation,
                "permission_generation": generation,
            },
            raise_on_error=True,
        )
        reset_inprocess_opt_in_cache()
        return recorded
