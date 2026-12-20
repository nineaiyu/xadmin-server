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


def _actor_label(actor: Any) -> str:
    if actor is None:
        return ""
    if isinstance(actor, str):
        return actor.strip()[:128]
    username = getattr(actor, "username", None)
    if username:
        return str(username).strip()[:128]
    return str(actor).strip()[:128]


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
    """写入一条插件审计记录（失败只告警，绝不抛出）；actor 文本同步记入 changes 便于字符串身份追溯."""

    action_text = str(action or "").strip()
    package_text = str(package_id or "").strip()
    actor_text = _actor_label(actor)
    audit_actor = actor
    if isinstance(actor, str) and actor_text:
        try:
            from django.contrib.auth import get_user_model

            matched = get_user_model().objects.filter(username=actor_text).first()
            if matched is not None:
                audit_actor = matched
        except Exception:  # noqa: BLE001 无用户表 / 未就绪时保持原 actor（changes 仍记录 actor 文本）
            pass
    payload: dict[str, Any] = {
        "action": action_text,
        "package_id": package_text,
        "version": str(version or ""),
        "state": str(state or ""),
        "error": str(error or ""),
        "detail": dict(detail) if detail else {},
    }
    if actor_text:
        payload["actor"] = actor_text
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
            creator=audit_actor,
            modifier=audit_actor,
        )
    except Exception as exc:  # noqa: BLE001 审计是旁路，失败只告警不阻断插件操作
        # 不记录 traceback：日志捕获器（pytest / 异步 handler）保留 traceback 可能延长
        # 插件模块引用生命周期，导致热重载后旧模块无法释放。
        logger.warning("写入插件审计记录失败：action=%s package=%s error=%s", action_text, package_text, str(exc))
    _record_lifecycle_event(payload, action=action_text, package_id=package_text, actor=actor)


def _record_lifecycle_event(
    payload: Mapping[str, Any],
    *,
    action: str,
    package_id: str,
    actor: Any,
) -> None:
    """把审计记录同步为结构化生命周期事件（best-effort，任何异常不阻断）。"""

    try:
        from devtools.services.plugin_runtime_control import record_lifecycle_event
    except ImportError:
        return
    detail = payload.get("detail")
    detail_map = detail if isinstance(detail, Mapping) else {}
    error = str(payload.get("error") or "")
    ok_value = bool(detail_map.get("ok")) if "ok" in detail_map else not bool(error)
    event_payload: dict[str, Any] = {
        "version": str(payload.get("version") or ""),
        "error": error,
        "detail": dict(detail_map),
        "ok": ok_value,
    }
    try:
        record_lifecycle_event(
            package_id,
            action,
            to_state=str(payload.get("state") or ""),
            actor=actor,
            payload=event_payload,
        )
    except Exception as exc:  # noqa: BLE001 事件写入是旁路，失败只告警
        logger.warning("写入插件生命周期事件失败：action=%s package=%s error=%s", action, package_id, str(exc))


def record_extension_audit(
    action: str,
    extension_id: str = "",
    *,
    version: str = "",
    ok: bool = True,
    error: str = "",
    detail: Mapping[str, Any] | None = None,
    actor: Any = None,
) -> None:
    """前端扩展管理操作审计（复用插件审计通道：operation / package / actor / detail）."""

    payload = {"ok": bool(ok), "kind": "runtime-extension", **(dict(detail or {}))}
    record_plugin_audit(
        action,
        extension_id,
        version=version,
        state="installed" if ok else "failed",
        error=error,
        detail=payload,
        actor=actor,
    )


def _lifecycle_audit_hook(payload: dict[str, Any]) -> None:
    """生命周期回调：把管理器状态转换载荷转为持久化审计记录（载荷带 actor 时透传）。"""

    record_plugin_audit(
        str(payload.get("hook") or payload.get("action") or ""),
        str(payload.get("package_id") or ""),
        version=str(payload.get("version") or ""),
        state=str(payload.get("state") or ""),
        error=str(payload.get("error") or ""),
        detail={"source": "lifecycle"},
        actor=payload.get("actor"),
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
