#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""第三方插件进程内执行（inprocess）的逐包管理员授权（DB 事件账本 + 审计）.

签名可信（verified）只说明来源与完整性，不授予「在宿主进程内执行」的权限。第三方包
默认只能走 subprocess 沙箱；管理员可用
``python manage.py xadmin package inprocess-opt-in <package_id> --actor ... --reason ...``
逐包显式授权，``inprocess-opt-out`` 撤销。授权与撤销各写一条 ``PackageLifecycleEvent``，
**最新一条事件即当前状态**（事件账本同时就是审计记录）。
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


def inprocess_opt_in_ids() -> frozenset[str]:
    """当前处于 inprocess 管理员授权状态的包 id 集合（最新一条授权/撤销事件生效）."""

    try:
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
        generation = bump_permission_generation(package_text, raise_on_error=True)
        if generation is None:
            raise RuntimeError("递增插件权限代次失败")
        return record_lifecycle_event(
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
