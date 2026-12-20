#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内核 JSON WebSocket 消费者基类（纯内核，不依赖业务 app）."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from channels.generic.websocket import AsyncWebsocketConsumer
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.utils import encoders

from common.core.response import API_SUCCESS_CODE
from common.core.ws.protocol import PROTOCOL_VERSION, CoreAction
from common.utils import get_logger

logger = get_logger(__name__)


class AsyncJsonWebsocket(AsyncWebsocketConsumer):
    """JSON WebSocket 消费者基类：鉴权判定、拒绝语义与协议帧组装.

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
        return json.dumps(content, cls=encoders.JSONEncoder, ensure_ascii=False)

    async def send_json(self, content: Any, close: Any = False) -> None:
        """编码给定内容为 JSON 并发送（``close`` 为真时发送后关闭连接）。"""

        await super().send(text_data=await self.encode_json(content), close=close)

    @classmethod
    async def decode_json(cls, text_data: Any) -> Any:
        return json.loads(text_data)

    async def send_base_json(
        self,
        action: str,
        data: Any = None,
        mid: Any = None,
        code: Any = API_SUCCESS_CODE,
        detail: Any = None,
        close: Any = False,
        **kwargs: Any,
    ) -> None:
        """
        action: 动作
        data: 数据
        mid: 消息ID，该ID和发送端的mid保持一致
        """
        content = {
            "code": code,
            "action": action,
            "detail": detail
            if detail
            else (_("Operation successful") if code == API_SUCCESS_CODE else _("Operation failed")),
            # aware UTC：与模型字段（timezone.now()）同口径
            "timestamp": str(timezone.now()),
            "v": PROTOCOL_VERSION,
        }
        if data:
            content["data"] = data
        if mid:
            content["mid"] = mid
        content.update(kwargs)
        await self.send_json(content, close)

    async def _send_base(self, event: Any) -> None:
        data = event["data"]
        if isinstance(data, str):
            await self.send_base_json(event["type"], data, mid=event.get("mid"))
        else:
            await self.send_base_json(data.get("action", event["type"]), data, mid=data.get("mid", event.get("mid")))

    async def ping(self, event: Any) -> None:
        await self.channel_layer.update_active_layers(self.group_name, self.channel_name)
        event["data"] = "pong"
        await self._send_base(event)

    async def push_message(self, event: Any) -> None:
        """系统推送消息到客户端（站内信 / 通知推送帧）。"""
        await self._send_base(event)


class JsonActionWebsocket(AsyncJsonWebsocket):
    """内核帧动作分发基类：JSON 解码 → 帧校验 → 按 ``CoreAction`` 分发.

    上行分发口径（全局 ``ws/message`` 通道与消息包共用，实现归属内核）：

    - ``ping`` 直收（不投 channel layer 队列，避免每心跳多 2 条 Redis 命令）；
    - ``userinfo`` / ``push_message`` 经 channel layer 交给同名事件方法；
    - 其余动作交子类 ``receive_json(action, data, content, **kwargs)``。

    子类可覆写 ``_valid_frame_data`` 补充动作专属载荷校验（消息包聊天动作沿用）。
    """

    def _valid_frame_data(self, action: Any, data: Any) -> bool:
        return True

    async def receive_json(self, action: Any, data: Any, content: Any, **kwargs: Any) -> None:
        pass

    async def receive_bytes(self, bytes_data: Any, **kwargs: Any) -> None:
        pass

    async def receive(self, text_data: Any = None, bytes_data: Any = None, **kwargs: Any) -> Any:
        if text_data:
            try:
                content = await self.decode_json(text_data)
            except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as e:
                logger.error("failed to decode json", exc_info=e)
                return
            if not isinstance(content, dict):
                logger.error("invalid ws frame payload type: %s", type(content).__name__)
                await self.close()
                return
            action = content.get("action")
            if not action:
                logger.error(f"action not exists. so close. {content}")
                await asyncio.sleep(3)
                await self.close()
                return
            mid = content.get("mid")
            # mid 来自客户端：先做长度/类型校验，避免任意长键与高频造键
            if isinstance(mid, str) and 0 < len(mid) <= 64:
                from common.core.ws.presence import set_mid_result_to_cache

                set_mid_result_to_cache(mid, content)
            data = content.get("data", {})
            if not self._valid_frame_data(action, data):
                logger.error("invalid ws action data type. action=%s", action)
                await self.close()
                return
            match action:
                case CoreAction.PING.value:
                    # 心跳直收：旧实现先把 ping 投进 channel layer 队列再由
                    # consumer 收回处理，每心跳多 2 条 Redis 命令；1000 连接时即
                    # 200 cmd/s 的纯开销。这里直接调用本 consumer 处理。
                    await self.ping({"type": "ping", "data": data, "mid": content.get("mid")})
                case CoreAction.USERINFO.value | CoreAction.PUSH_MESSAGE.value:
                    await self.channel_layer.send(self.channel_name, {"type": action, "data": data})
                case _:
                    await self.receive_json(action, data, content, **kwargs)
            return
        if bytes_data:
            return await self.receive_bytes(bytes_data, **kwargs)

        raise ValueError("No text section for incoming WebSocket frame!")
