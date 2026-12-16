#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : base
# author : ly_13
# date : 3/27/2025
import asyncio
import json
from typing import Any

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.utils import encoders

from common.core.response import API_SUCCESS_CODE
from common.decorators import cached_method
from common.utils import get_logger
from identity.contracts import serialize_user_info

from .protocol import PROTOCOL_VERSION, MessageAction
from .utils import set_mid_result_to_cache

logger = get_logger(__name__)


@database_sync_to_async  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@cached_method()
def get_userinfo(user: Any) -> Any:
    return serialize_user_info(user)


class AsyncJsonWebsocket(AsyncWebsocketConsumer):
    user: None
    group_name: str

    def is_authenticated(self) -> bool:
        """连接身份是否有效。

        ``AuthMiddlewareStack`` 在未认证时注入 ``AnonymousUser``（truthy），
        只做 ``if not user`` 会把匿名连接当成已登录，后续只能靠权限检查落到 4403
        ——前端无法区分「未登录」与「无权限」。
        """
        user = self.scope.get("user")
        return bool(user and getattr(user, "is_authenticated", False))

    async def reject(self, code: int) -> None:
        """鉴权/授权失败：先 accept 再按业务码关闭。

        未 accept 就 close 会被 ASGI 服务器降级成握手阶段的 HTTP 403，浏览器侧只能
        拿到 1006，前端 ``4401`` / ``4403`` 终态分支永远不可达（真实 nginx 代理已实测）。
        """
        await self.accept()
        await self.close(code)

    @classmethod
    async def encode_json(cls, content: Any) -> Any:
        return json.dumps(content, cls=encoders.JSONEncoder, ensure_ascii=False)

    async def send_json(self, content: Any, close: Any = False) -> None:
        """
        Encode the given content as JSON and send it to the client.
        """
        await super().send(text_data=await self.encode_json(content), close=close)

    @classmethod
    async def decode_json(cls, text_data: Any) -> Any:
        return json.loads(text_data)

    async def receive_json(self, action: Any, data: Any, content: Any, **kwargs: Any) -> None:
        """
        数据格式如下：
        {
            "action": "chat_message",
            "data": ""
        }
        """
        pass

    async def receive_bytes(self, bytes_data: Any, **kwargs: Any) -> None:

        pass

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
                set_mid_result_to_cache(mid, content)
            data = content.get("data", {})
            # 聊天类上行必须是对象；ping/userinfo 等控制帧允许空载荷
            if action in (
                MessageAction.CHAT_MESSAGE.value,
                MessageAction.CHAT_REACTION.value,
                MessageAction.CHAT_READ.value,
            ) and not isinstance(data, dict):
                logger.error("invalid ws action data type. action=%s", action)
                await self.close()
                return
            match action:
                case MessageAction.PING.value:
                    # 心跳直收。旧实现先把 ping 投进 channel layer 队列再由
                    # consumer 收回处理，每心跳多 2 条 Redis 命令；1000 连接时即
                    # 200 cmd/s 的纯开销。这里直接调用本 consumer 处理。
                    await self.ping({"type": "ping", "data": data, "mid": content.get("mid")})
                case MessageAction.USERINFO.value | MessageAction.PUSH_MESSAGE.value:
                    await self.channel_layer.send(self.channel_name, {"type": action, "data": data})
                case _:
                    await self.receive_json(action, data, content, **kwargs)
            return
        if bytes_data:
            return await self.receive_bytes(bytes_data, **kwargs)

        raise ValueError("No text section for incoming WebSocket frame!")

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

    async def userinfo(self, event: Any) -> None:
        event["data"] = await get_userinfo(self.user)
        await self._send_base(event)

    # 系统推送消息到客户端，推送消息格式如下：{"timestamp": 1709714533.5625794, "action": "push_message", "data": {"message_type": 11}}
    async def push_message(self, event: Any) -> None:
        await self._send_base(event)

    async def chat_message(self, event: Any) -> None:
        await self._send_base(event)
