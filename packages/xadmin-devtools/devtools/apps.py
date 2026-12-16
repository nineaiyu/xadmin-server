#!/usr/bin/env python
# -*- coding:utf-8 -*-
from django.apps import AppConfig


class DevtoolsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "devtools"

    def ready(self) -> None:
        """接入运行时插件热加载（默认开启；显式 XADMIN_PLUGIN_RUNTIME_WATCH=0 关闭；pytest/管理命令跳过）。"""

        from devtools.services.plugin_runtime_startup import maybe_start_runtime_watch

        maybe_start_runtime_watch()
