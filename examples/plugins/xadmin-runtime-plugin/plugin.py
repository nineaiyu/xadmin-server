#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""xadmin 运行时插件示例：服务 / 搜索扩展点贡献 / 生命周期事件订阅与热更新演示。"""

from typing import Any

GREETING = "hello from xadmin_runtime_plugin"
SERVICE_TOKEN = "xadmin_runtime_plugin.greeter"
PING_TOKEN = "xadmin_runtime_plugin.ping"
SEARCH_CONTRIBUTION_ID = "xadmin_runtime_plugin.search"
PING_VALUE = "pong"
PACKAGE_ID = "xadmin_runtime_plugin"


def greet(name: str = "world") -> str:
    """示例服务实现：返回当前版本问候语（修改 GREETING 后 reload 可热更新）。"""
    return f"{GREETING}, {name}"


def search(query: str, context: Any = None) -> list[dict[str, Any]]:
    """``core.search.provider`` 贡献：按查询返回一条示例命中。"""
    return [
        {
            "title": "Xadmin Runtime Plugin",
            "value": f"{GREETING}:{query}",
            "source": PACKAGE_ID,
        }
    ]


def _on_lifecycle(event: Any) -> None:
    """订阅 ``core.plugin.lifecycle`` 领域事件（载荷含 hook / package_id / state）。"""
    payload = getattr(event, "payload", None) or {}
    if payload.get("package_id") == PACKAGE_ID:
        # 示例插件只声明订阅关系；真实插件可按 hook 做指标统计 / 外部同步
        return


def register(ctx: Any) -> None:
    """启用时装配：登记服务、标准扩展点贡献与生命周期事件订阅。"""
    ctx.provide_service(SERVICE_TOKEN, lambda: greet, lifetime="singleton", replace=True)
    ctx.provide_service(PING_TOKEN, lambda: PING_VALUE, lifetime="singleton", replace=True)
    ctx.register_extension("core.search.provider", SEARCH_CONTRIBUTION_ID, search, priority=10, replace=True)
    ctx.on_event("core.plugin.lifecycle", _on_lifecycle)


def on_load(ctx: Any) -> None:
    """模块加载完成回调。"""


def on_enable(ctx: Any) -> None:
    """插件启用回调（register 之后调用）。"""


def on_disable(ctx: Any) -> None:
    """插件禁用回调（撤销注册之前调用）。"""


def on_unload(ctx: Any) -> None:
    """插件卸载回调。"""


def handle_hook(event: str, payload: dict[str, Any]) -> None:
    """生命周期转换通知（可选）：记录本插件生命周期事件。"""
