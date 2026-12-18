#!/usr/bin/env python
# -*- coding:utf-8 -*-
from django.apps import AppConfig


class DevtoolsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "devtools"

    def ready(self) -> None:
        """接入运行时插件热加载、存储后端与控制面（严格模式下存储后端 fail-fast）。"""

        from django.core.exceptions import ImproperlyConfigured

        from common.utils import get_logger
        from devtools.services.plugin_runtime_startup import maybe_start_runtime_watch, process_role
        from devtools.services.plugin_runtime_storage import register_django_storage_backend
        from devtools.services.plugin_trust_policy import runtime_strict_security_enabled

        logger = get_logger(__name__)
        maybe_start_runtime_watch()
        if not register_django_storage_backend():
            if runtime_strict_security_enabled():
                raise ImproperlyConfigured(
                    "运行时插件持久化存储后端注册失败：生产严格模式（XADMIN_PLUGIN_STRICT_SECURITY）要求可用的 ORM 存储后端（devtools_runtime_plugin_record）"
                )
            logger.warning("运行时插件存储后端注册失败，当前为内存后端（非严格模式放行）")
        try:
            from common.core.plugin.permissions import set_default_grant_resolver
            from devtools.services.plugin_control_plane import package_granted_permissions

            set_default_grant_resolver(package_granted_permissions)
        except Exception:  # noqa: BLE001 授权解析器接线失败不得阻断宿主启动
            logger.warning("登记运行时插件授权解析器失败（已忽略）", exc_info=True)
        try:
            from common.core.events import list_event_outboxes, register_event_outbox
            from devtools.services.event_outbox import enqueue_domain_event

            if enqueue_domain_event not in list_event_outboxes():
                register_event_outbox(enqueue_domain_event)
        except Exception:  # noqa: BLE001 出箱 sink 接线失败不得阻断宿主启动
            logger.warning("登记领域事件出箱 sink 失败（已忽略）", exc_info=True)
        if process_role() in {"test", "cli"}:
            return
        try:
            from devtools.services.plugin_audit import register_plugin_audit_hooks

            register_plugin_audit_hooks()
        except Exception:  # noqa: BLE001 审计接线失败不得阻断宿主启动
            logger.warning("接入运行时插件审计钩子失败（已忽略）", exc_info=True)
