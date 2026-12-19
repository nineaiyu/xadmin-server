#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件运行时只读观测：单插件描述与健康快照（JSON 友好）."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from common.core.plugin.lifecycle_errors import state_counts
from common.core.plugin.lifecycle_models import PluginRecord, PluginStatus, copy_status
from common.core.plugin.lifecycle_worker import PersistentPluginWorker
from common.core.plugin.standard_points import LIFECYCLE_HOOK_POINT

if TYPE_CHECKING:
    from common.core.plugin.lifecycle_runtime import PluginRuntimeManager


def _status_snapshot(record: PluginRecord) -> PluginStatus:
    status = copy_status(record.status)
    worker = record.worker
    if isinstance(worker, PersistentPluginWorker):
        status.worker = worker.info()
    return status


def describe_plugin(manager: PluginRuntimeManager, package_id: str) -> dict[str, Any]:
    """单插件描述：状态快照 + 上下文累计登记计数 + 持久 worker 状态。"""
    from common.core.plugin.lifecycle_port import LifecycleHostPort

    port = LifecycleHostPort(manager)
    with port.observation_lock():
        record = port.require_record(package_id)
        data = _status_snapshot(record).to_dict()
        if record.context is not None:
            data["registered"] = record.context.registered
        return data


def health_snapshot(manager: PluginRuntimeManager) -> dict[str, Any]:
    """运行时健康快照：插件状态、错误、沙箱统计 / 熔断与最近一次转换。"""
    from common.core.plugin.lifecycle_port import LifecycleHostPort

    port = LifecycleHostPort(manager)
    with port.observation_lock():
        statuses = [_status_snapshot(record) for record in port.record_snapshots()]
        last_transition = port.last_transition()
        hook_count = len(manager.extension_registry.list_contributions(LIFECYCLE_HOOK_POINT))
    return {
        "plugins": [status.to_dict() for status in statuses],
        "counts": {"total": len(statuses), "by_state": state_counts([status.state for status in statuses])},
        "errors": {status.package_id: status.last_error for status in statuses if status.last_error},
        "sandbox": manager.sandbox_manager.health_snapshot(),
        "lifecycle_hooks": hook_count,
        "last_transition": last_transition,
    }
