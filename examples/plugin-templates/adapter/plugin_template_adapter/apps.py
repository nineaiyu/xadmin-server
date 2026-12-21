#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Adapter 适配器 AppConfig：应用装配时注册适配器扩展点贡献。"""

from django.apps import AppConfig

from plugin_template_adapter.adapter import register_adapter


class PluginTemplateAdapterConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "plugin_template_adapter"
    verbose_name = "Plugin Template Adapter"

    def ready(self) -> None:
        """应用就绪时注册适配器扩展点贡献（幂等，``replace=True``）。"""
        register_adapter()
