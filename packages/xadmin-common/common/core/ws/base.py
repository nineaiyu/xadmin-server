#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内核 JSON WebSocket 消费者基类（纯内核，不依赖业务 app）."""

from __future__ import annotations

import json
from typing import Any

from channels.generic.websocket import AsyncWebsocketConsumer


class AsyncJsonWebsocket(AsyncWebsocketConsumer):
    """JSON WebSocket 消费者基类：鉴权判定与 ``accept → close(code)`` 拒绝语义.

    ``reject(code, reason=...)`` 先 ``accept()`` 再按业务码关闭：未 accept 直接 close 会被
    ASGI 服务器降级成握手阶段的 HTTP 403，浏览器侧只能拿到 1006，前端 ``4401`` / ``4403``
    终态分支将永远不可达（真实 nginx 代理已实测）。
    """

    user: None
    group_name: str

    def is_authenticated(self) -> bool:
        """连接身份是否有效（``AnonymousUser`` 为 truthy 但 ``is_authenticated`` 为假）。"""

        user = self.scope.get("user")
        return bool(user and getattr(user, "is_authenticated", False))

    async def reject(self, code: int, reason: str = "") -> None:
        """鉴权 / 授权失败：先 accept 再按业务码关闭（可带关闭原因）。"""

        await self.accept()
        if reason:
            await self.close(code=code, reason=reason)
        else:
            await self.close(code=code)

    @classmethod
    async def encode_json(cls, content: Any) -> Any:
        return json.dumps(content, ensure_ascii=False)

    async def send_json(self, content: Any, close: Any = False) -> None:
        """编码给定内容为 JSON 并发送（``close`` 为真时发送后关闭连接）。"""

        await super().send(text_data=await self.encode_json(content), close=close)

    @classmethod
    async def decode_json(cls, text_data: Any) -> Any:
        return json.loads(text_data)
