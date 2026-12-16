#!/usr/bin/env python
# -*- coding:utf-8 -*-
from django.apps import AppConfig


class DevtoolsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "devtools"

    def ready(self) -> None:
        """按需接入运行时插件热加载（仅 XADMIN_PLUGIN_RUNTIME_WATCH=1 且非 pytest / 管理命令时启用）。"""

        from devtools.services.plugin_runtime_startup import maybe_start_runtime_watch

        maybe_start_runtime_watch()
