#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件 WebSocket 消费者（示例）：``ws/plugin-demo/`` → 就绪回执。

二开 WS 通道约定：

- 用 SDK 基类 ``common.plugin_sdk.AsyncJsonWebsocket``（等价 ``xadmin.sdk.AsyncJsonWebsocket``），
  不 import 宿主业务 app 的内部实现（跨 app 耦合是二开最常见的返工来源）；
- **必须自行鉴权**：内核的 ASGI 栈完成认证并注入 ``scope["user"]``，但准入判断在
  消费者一侧——用基类的 ``reject(4401)``（先 ``accept()`` 再按业务码 ``close``，与内核
  既有口径一致）。未 accept 直接 close 会被 ASGI 服务器降级为握手阶段的 HTTP 403，
  浏览器只会看到 1006，前端的 4401 终态分支将永远不可达；
- 模块停用时本通道由 ``ModuleTrimWebsocketMiddleware`` 在准入层拒绝（4404），
  消费者不会收到 connect。
"""

from typing import Any

from common.plugin_sdk import AsyncJsonWebsocket


class PluginDemoConsumer(AsyncJsonWebsocket):
    """示例通道：连接就绪回执（演示二开 WS 通道的接入与裁剪）。"""

    async def connect(self) -> None:
        if not self.is_authenticated():
            await self.reject(4401)
            return
        await self.accept()
        await self.send_json({"action": "plugin_demo_ready", "data": {"module": "demo_plugin"}})

    async def receive_json(self, content: Any, **kwargs: Any) -> None:
        # 示例：原样回显（生产插件请按 protocol 约定定义 action 白名单）
        await self.send_json({"action": "plugin_demo_echo", "data": content})
