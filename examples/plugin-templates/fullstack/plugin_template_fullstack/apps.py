#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件 AppConfig：应用装配入口（INSTALLED_APPS 路径）。

装配链：宿主 ``config.yml`` 的 ``XADMIN_APPS`` 追加 ``plugin_template_fullstack`` 后，
``server/settings/apps.py::build_installed_apps`` 把它装配进 INSTALLED_APPS；
``config.py::URLPATTERNS`` 的路由随之自动注入，``xadmin.json`` 的 ``modules`` 声明自动进入清单。

需要精确控制注入时序（如内核契约注入）时写在 ``ready()`` 里：它先于
``common.apps.CommonConfig.ready()`` 执行，注入即刻生效。
"""

from django.apps import AppConfig


class PluginTemplateFullstackConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "plugin_template_fullstack"
    verbose_name = "Plugin Template Fullstack"

    def ready(self) -> None:
        """插件装配完成后的钩子（当前无契约注入，按需在此注册）。"""
