#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件持久化审计：生命周期转换与启停操作写入 ``OperationLog``.

审计是旁路能力：无数据库 / 未迁移 / 审计 app 不可用时只记录告警日志，
绝不阻断插件启停、热重载或宿主启动。写入统一走 ``audit.services.recorder.record``
（延迟导入，避免模块导入期加载 Django 模型）。
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from common.utils import get_logger

if TYPE_CHECKING:
    from common.core.plugin.lifecycle import PluginRuntimeManager

logger = get_logger(__name__)

#: 审计模块标签（``OperationLog.module``）
AUDIT_MODULE = "plugin:lifecycle"

#: 已登记审计回调的管理器（弱引用，测试重建管理器后可再次登记）
_REGISTERED_MANAGERS: weakref.WeakSet[Any] = weakref.WeakSet()


def record_plugin_audit(
    action: str,
    package_id: str = "",
    *,
    version: str = "",
    state: str = "",
    error: str = "",
    detail: Mapping[str, Any] | None = None,
    actor: Any = None,
) -> None:
    """写入一条插件审计记录（失败只告警，绝不抛出）。"""

    action_text = str(action or "").strip()
    package_text = str(package_id or "").strip()
    payload: dict[str, Any] = {
        "action": action_text,
        "package_id": package_text,
        "version": str(version or ""),
        "state": str(state or ""),
        "error": str(error or ""),
        "detail": dict(detail) if detail else {},
    }
    summary = " ".join(part for part in (action_text, package_text) if part) or "plugin"
    if payload["state"]:
        summary = f"{summary} state={payload['state']}"
    if payload["error"]:
        summary = f"{summary} error={payload['error']}"
    try:
        from audit.contracts import record

        record(
            module=AUDIT_MODULE,
            object_pk=package_text or None,
            response_result=summary,
            changes=payload,
            creator=actor,
            modifier=actor,
        )
    except Exception:  # noqa: BLE001 审计是旁路，失败只告警不阻断插件操作
        logger.warning("写入插件审计记录失败：action=%s package=%s", action_text, package_text, exc_info=True)


def _lifecycle_audit_hook(payload: dict[str, Any]) -> None:
    """生命周期回调：把管理器状态转换载荷转为持久化审计记录。"""

    record_plugin_audit(
        str(payload.get("hook") or payload.get("action") or ""),
        str(payload.get("package_id") or ""),
        version=str(payload.get("version") or ""),
        state=str(payload.get("state") or ""),
        error=str(payload.get("error") or ""),
        detail={"source": "lifecycle"},
    )


def register_plugin_audit_hooks(manager: PluginRuntimeManager | None = None) -> bool:
    """向插件运行时管理器登记生命周期审计回调（幂等；失败只告警并返回 ``False``）。"""

    try:
        target = manager
        if target is None:
            from common.core.plugin.lifecycle import get_plugin_manager

            target = get_plugin_manager()
        if target in _REGISTERED_MANAGERS:
            return True
        try:
            target.register_lifecycle_audit_hook(_lifecycle_audit_hook)
        except ValueError:
            # 回调已登记在该管理器上（外部已接线或重复调用）：视为成功
            pass
        _REGISTERED_MANAGERS.add(target)
        return True
    except Exception:  # noqa: BLE001 启动期审计接线失败只告警，不阻断宿主启动
        logger.warning("登记插件生命周期审计回调失败（已忽略）", exc_info=True)
        return False
