#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""生命周期观测广播：扩展点钩子、领域事件、审计回调与插件 ``handle_hook``.

每次状态转换都会触发以下观测面，且任一观测面失败都不得阻断状态迁移：

1. ``core.lifecycle.hook`` 扩展点广播（扩展点自身故障隔离）；
2. 目标插件模块可选导出的 ``handle_hook(event, payload)``（权限作用域 + 沙箱隔离）；
3. 管理器登记的生命周期审计回调列表（拷贝载荷，逐项隔离）；
4. ``core.plugin.lifecycle`` 领域事件（``version="1"``，``source="xadmin"``）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from common.core.events import emit_event
from common.core.plugin.lifecycle_errors import PluginState
from common.core.plugin.lifecycle_loader import get_callback
from common.core.plugin.lifecycle_subprocess import run_subprocess_hook
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT
from common.utils import get_logger

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_models import PluginRecord
    from common.core.plugin.lifecycle_runtime import PluginRuntimeManager

logger = get_logger(__name__)

#: 生命周期领域事件名
LIFECYCLE_EVENT_NAME = "core.plugin.lifecycle"


def _call_hook_point(manager: PluginRuntimeManager, payload: dict[str, Any]) -> None:
    try:
        from common.core.plugin.hub import get_extension_hub

        get_extension_hub().call(LIFECYCLE_HOOK_POINT, dict(payload))
    except BaseException:  # noqa: BLE001 生命周期钩子广播故障隔离（含 SystemExit）：不得阻断状态迁移
        logger.exception("生命周期钩子调用失败：%s", payload)


def _call_plugin_hook(record: PluginRecord, payload: dict[str, Any]) -> None:
    if record.status.mode == "subprocess" and record.module is None:
        try:
            result = run_subprocess_hook(record, payload)
        except BaseException:  # noqa: BLE001 子进程 handle_hook 异常隔离（含 SystemExit）
            logger.exception("插件 handle_hook 子进程调用失败：%s", payload)
            return
        if result is not None and not result.ok:
            logger.warning("插件 handle_hook 失败（已隔离）：package=%s error=%s", payload["package_id"], result.error)
        return
    callback = get_callback(record.module, "handle_hook")
    if callback is None or record.context is None:
        return
    try:
        result = record.context.execute(callback, payload.get("hook"), dict(payload))
    except BaseException:  # noqa: BLE001 插件 handle_hook 异常隔离（含 SystemExit）
        logger.exception("插件 handle_hook 调用失败：%s", payload)
        return
    if not result.ok:
        logger.warning("插件 handle_hook 失败（已隔离）：package=%s error=%s", payload["package_id"], result.error)


def _call_audit_hooks(hooks: list[Any], payload: dict[str, Any]) -> None:
    for hook in hooks:
        try:
            hook(dict(payload))
        except BaseException:  # noqa: BLE001 生命周期审计回调故障隔离（含 SystemExit）：不得阻断状态迁移
            logger.exception("生命周期审计回调失败：%r", hook)


def _actor_text(actor: Any) -> str:
    """载荷 actor 归一为可 JSON 序列化的文本标识（用户名 / 字符串）。"""

    if isinstance(actor, str):
        return actor.strip()[:128]
    username = getattr(actor, "username", None)
    if username:
        return str(username).strip()[:128]
    return str(actor).strip()[:128]


def notify_lifecycle(
    manager: PluginRuntimeManager,
    record: PluginRecord,
    action: str,
    state: PluginState,
    *,
    error: str = "",
    actor: Any = None,
) -> dict[str, Any]:
    """广播一次生命周期转换并返回载荷（异常全部隔离，不影响调用方）。"""
    payload: dict[str, Any] = {
        "hook": action,
        "package_id": record.descriptor.package_id,
        "version": record.status.version,
        "state": str(state),
    }
    if error:
        payload["error"] = error
    if actor is not None:
        payload["actor"] = _actor_text(actor)
    from common.core.plugin.lifecycle_port import LifecycleHostPort

    hooks = LifecycleHostPort(manager).record_transition(payload)
    _call_hook_point(manager, payload)
    _call_plugin_hook(record, payload)
    _call_audit_hooks(hooks, payload)
    try:
        emit_event(LIFECYCLE_EVENT_NAME, dict(payload), version="1", source="xadmin")
    except BaseException:  # noqa: BLE001 生命周期事件广播失败（含 SystemExit）不影响主流程
        logger.exception("生命周期事件广播失败：%s", payload)
    logger.info("插件生命周期：package=%s action=%s state=%s", payload["package_id"], action, state)
    return payload
