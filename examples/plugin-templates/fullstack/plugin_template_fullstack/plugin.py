#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Fullstack 运行时入口：``plugin.py`` 生命周期回调示例。

宿主 ``PluginRuntimeManager`` 按约定加载本模块，在权限作用域与沙箱内调用：
``register(ctx)``（启用时装配）/ ``on_load`` / ``on_enable`` / ``on_disable`` / ``on_unload``。
清单已声明最小权限（service.register / extension.register / event.subscribe）与默认沙箱声明。
"""

from typing import Any

VALUE = "v1"


def greet(name: str = "world") -> str:
    """示例服务：返回当前版本问候语（修改 VALUE 后 reload 可热更新）。"""
    return f"{VALUE}: {name}"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    """示例搜索扩展点贡献（core.search.provider）：按查询返回一条命中。"""
    return [{"title": "Plugin Template Fullstack", "value": f"{VALUE}:{query}"}]


def register(ctx: Any) -> None:
    """启用时装配：登记示例服务与扩展点贡献。"""
    ctx.provide_service("plugin_template_fullstack.greeter", lambda: greet, lifetime="singleton", replace=True)
    ctx.register_extension("core.search.provider", "plugin_template_fullstack.search", search, priority=0, replace=True)


def on_load(ctx: Any) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any) -> None:
    """插件启用回调（register 之后调用）。"""


def on_disable(ctx: Any) -> None:
    """插件禁用回调（撤销注册之前调用）。"""


def on_unload(ctx: Any) -> None:
    """插件卸载回调。"""
