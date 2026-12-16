#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""任务域对外契约门面（``task.contracts``）。

跨 app 消费任务与 Webhook 能力统一经此导入：任务 / 导出 / Webhook 模型、
Webhook 投递与签名工具、导出导入实现、进度上报与清理实现体。实现落在
``task.services`` / ``task.utils``；本模块只做 PEP 562 惰性同源再导出
（对象 ``is`` 恒等，不复制实现）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "EVENT_CATALOG",  # noqa: F822
    "MAX_ATTEMPTS",  # noqa: F822
    "RETRY_BASE_SECONDS",  # noqa: F822
    "RETRY_MAX_SECONDS",  # noqa: F822
    "DisplayRelatedField",  # noqa: F822
    "ExportRecord",  # noqa: F822
    "KIND_REPORT",  # noqa: F822
    "KIND_TASK",  # noqa: F822
    "TaskCancelled",  # noqa: F822
    "TaskExecution",  # noqa: F822
    "WebhookDelivery",  # noqa: F822
    "WebhookSubscription",  # noqa: F822
    "auto_clean_black_token",  # noqa: F822
    "build_payload",  # noqa: F822
    "clean_export_records",  # noqa: F822
    "clean_import_records",  # noqa: F822
    "clean_task_executions",  # noqa: F822
    "decrypt_secret",  # noqa: F822
    "deliver_webhook",  # noqa: F822
    "dispatch_deliveries",  # noqa: F822
    "emit_webhook_event",  # noqa: F822
    "encrypt_secret",  # noqa: F822
    "ensure_tasks_registered",  # noqa: F822
    "event_catalog_payload",  # noqa: F822
    "get_event_label",  # noqa: F822
    "loopback_allowed",  # noqa: F822
    "mark_execution_revoked",  # noqa: F822
    "mime_type_for",  # noqa: F822
    "outbound_allowed_hosts",  # noqa: F822
    "persist_export_artifact",  # noqa: F822
    "run_async_export",  # noqa: F822
    "run_async_import",  # noqa: F822
    "send_test_delivery",  # noqa: F822
    "sign_payload",  # noqa: F822
    "update_progress",  # noqa: F822
    "validate_events",  # noqa: F822
    "validate_url",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块
_LAZY_EXPORTS = {
    "EVENT_CATALOG": "task.services",
    "MAX_ATTEMPTS": "task.services",
    "RETRY_BASE_SECONDS": "task.services",
    "RETRY_MAX_SECONDS": "task.services",
    "DisplayRelatedField": "task.services",
    "ExportRecord": "task.services",
    "KIND_REPORT": "task.services",
    "TaskExecution": "task.services",
    "WebhookDelivery": "task.services",
    "WebhookSubscription": "task.services",
    "auto_clean_black_token": "task.services",
    "build_payload": "task.services",
    "clean_export_records": "task.services",
    "clean_import_records": "task.services",
    "clean_task_executions": "task.services",
    "decrypt_secret": "task.services",
    "deliver_webhook": "task.services",
    "dispatch_deliveries": "task.services",
    "emit_webhook_event": "task.services",
    "encrypt_secret": "task.services",
    "event_catalog_payload": "task.services",
    "get_event_label": "task.services",
    "loopback_allowed": "task.services",
    "mime_type_for": "task.services",
    "outbound_allowed_hosts": "task.services",
    "persist_export_artifact": "task.services",
    "run_async_export": "task.services",
    "run_async_import": "task.services",
    "send_test_delivery": "task.services",
    "sign_payload": "task.services",
    "validate_events": "task.services",
    "validate_url": "task.services",
    "ensure_tasks_registered": "task.services.periodic",
    "KIND_TASK": "task.utils.task_progress",
    "TaskCancelled": "task.utils.task_center",
    "mark_execution_revoked": "task.utils.task_center",
    "update_progress": "task.utils.task_progress",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from task.services import EVENT_CATALOG as EVENT_CATALOG  # noqa: F401
    from task.services import KIND_REPORT as KIND_REPORT  # noqa: F401
    from task.services import MAX_ATTEMPTS as MAX_ATTEMPTS  # noqa: F401
    from task.services import RETRY_BASE_SECONDS as RETRY_BASE_SECONDS  # noqa: F401
    from task.services import RETRY_MAX_SECONDS as RETRY_MAX_SECONDS  # noqa: F401
    from task.services import DisplayRelatedField as DisplayRelatedField  # noqa: F401
    from task.services import ExportRecord as ExportRecord  # noqa: F401
    from task.services import TaskExecution as TaskExecution  # noqa: F401
    from task.services import WebhookDelivery as WebhookDelivery  # noqa: F401
    from task.services import WebhookSubscription as WebhookSubscription  # noqa: F401
    from task.services import auto_clean_black_token as auto_clean_black_token  # noqa: F401
    from task.services import build_payload as build_payload  # noqa: F401
    from task.services import clean_export_records as clean_export_records  # noqa: F401
    from task.services import clean_import_records as clean_import_records  # noqa: F401
    from task.services import clean_task_executions as clean_task_executions  # noqa: F401
    from task.services import decrypt_secret as decrypt_secret  # noqa: F401
    from task.services import deliver_webhook as deliver_webhook  # noqa: F401
    from task.services import dispatch_deliveries as dispatch_deliveries  # noqa: F401
    from task.services import emit_webhook_event as emit_webhook_event  # noqa: F401
    from task.services import encrypt_secret as encrypt_secret  # noqa: F401
    from task.services import event_catalog_payload as event_catalog_payload  # noqa: F401
    from task.services import get_event_label as get_event_label  # noqa: F401
    from task.services import loopback_allowed as loopback_allowed  # noqa: F401
    from task.services import mime_type_for as mime_type_for  # noqa: F401
    from task.services import outbound_allowed_hosts as outbound_allowed_hosts  # noqa: F401
    from task.services import persist_export_artifact as persist_export_artifact  # noqa: F401
    from task.services import run_async_export as run_async_export  # noqa: F401
    from task.services import run_async_import as run_async_import  # noqa: F401
    from task.services import send_test_delivery as send_test_delivery  # noqa: F401
    from task.services import sign_payload as sign_payload  # noqa: F401
    from task.services import validate_events as validate_events  # noqa: F401
    from task.services import validate_url as validate_url  # noqa: F401
    from task.services.periodic import ensure_tasks_registered as ensure_tasks_registered  # noqa: F401
    from task.utils.task_center import TaskCancelled as TaskCancelled  # noqa: F401
    from task.utils.task_center import mark_execution_revoked as mark_execution_revoked  # noqa: F401
    from task.utils.task_progress import KIND_TASK as KIND_TASK  # noqa: F401
    from task.utils.task_progress import update_progress as update_progress  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
