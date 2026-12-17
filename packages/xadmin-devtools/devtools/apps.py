#!/usr/bin/env python
# -*- coding:utf-8 -*-
from django.apps import AppConfig


class DevtoolsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "devtools"

    def ready(self) -> None:
        """接入运行时插件热加载、存储后端与生命周期审计（失败不阻断启动）。"""

        from devtools.services.plugin_runtime_startup import maybe_start_runtime_watch, process_role
        from devtools.services.plugin_runtime_storage import register_django_storage_backend

        maybe_start_runtime_watch()
        register_django_storage_backend()
        if process_role() in {"test", "cli"}:
            return
        try:
            from devtools.services.plugin_audit import register_plugin_audit_hooks

            register_plugin_audit_hooks()
        except Exception:  # noqa: BLE001 审计接线失败不得阻断宿主启动
            from common.utils import get_logger

            get_logger(__name__).warning("接入运行时插件审计钩子失败（已忽略）", exc_info=True)
