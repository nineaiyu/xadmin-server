#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : base
# author : ly_13
# date : 3/27/2025
from typing import Any

from channels.db import database_sync_to_async

from common.core.ws.base import JsonActionWebsocket as _KernelJsonActionWebsocket
from common.decorators import cached_method
from common.utils import get_logger
from identity.contracts import serialize_user_info

from .protocol import MessageAction

logger = get_logger(__name__)


@database_sync_to_async  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@cached_method()
def get_userinfo(user: Any) -> Any:
    return serialize_user_info(user)


class AsyncJsonWebsocket(_KernelJsonActionWebsocket):
    """聊天域 WS 消费者：继承内核帧编解码、动作分发与拒绝语义，补充聊天载荷校验。"""

    def _valid_frame_data(self, action: Any, data: Any) -> bool:
        # 聊天类上行必须是对象；ping/userinfo 等控制帧允许空载荷
        return not (
            action
            in (
                MessageAction.CHAT_MESSAGE.value,
                MessageAction.CHAT_REACTION.value,
                MessageAction.CHAT_READ.value,
            )
            and not isinstance(data, dict)
        )

    async def receive_json(self, action: Any, data: Any, content: Any, **kwargs: Any) -> None:
        """
        数据格式如下:
        {
            "action": "chat_message",
            "data": ""
        }
        """
        pass

    async def receive_bytes(self, bytes_data: Any, **kwargs: Any) -> None:

        pass

    async def userinfo(self, event: Any) -> None:
        event["data"] = await get_userinfo(self.user)
        await self._send_base(event)

    async def chat_message(self, event: Any) -> None:
        await self._send_base(event)
