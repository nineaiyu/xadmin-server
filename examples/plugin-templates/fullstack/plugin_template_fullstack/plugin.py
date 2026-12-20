#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Fullstack 运行时入口：``plugin.py`` 生命周期回调示例。

清单默认 ``sandbox.mode="subprocess"``（安全默认）：宿主在持久子进程 worker 中加载本模块，
不提供 ``ctx``；``on_enable`` 内通过 ``xadmin_host`` 宿主代理登记受控能力（清单已声明
``extension.register`` / ``event.subscribe``，宿主按权限校验执行）。
需要 ``ctx.provide_service`` 等进程内能力的受信插件可用 ``xadmin package create
--trusted-inprocess``（或等价环境变量 ``XADMIN_PACKAGE_TRUSTED_INPROCESS=1``）生成 inprocess 版本。
"""

from typing import Any

import xadmin_host

VALUE = "v1"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    """示例搜索扩展点贡献（core.search.provider）：按查询返回一条命中。"""
    return [{"title": "Plugin Template Fullstack", "value": f"{VALUE}:{query}"}]


def on_load(ctx: Any = None) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any = None) -> None:
    """插件启用回调：经宿主代理登记搜索扩展点贡献（权限 extension.register）。"""
    xadmin_host.register_extension(
        "core.search.provider",
        "plugin_template_fullstack.search",
        "search",
        priority=0,
        replace=True,
    )


def on_disable(ctx: Any = None) -> None:
    """插件禁用回调（宿主按上下文自动撤销贡献）。"""


def on_unload(ctx: Any = None) -> None:
    """插件卸载回调。"""
