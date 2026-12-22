#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全局通知 / 会话 WebSocket 通道（ws/message/<group>/<username>）。

归属身份域内核：全站通知推送（站内信实时帧）、登录日志与会话登记、在线态心跳，
是内核登录与通知链路的通道；聊天室专用通道在消息包 ``message/ws/consumers.py``
（ws/chat/）。原先实现寄居 message 包，摘除该包后通道随之消失并导致前端通知
连接持续报错（「摘了还在跑」的反向半残）；迁移到 identity 后核心应用始终装配，
message 包可独立摘除。
"""

import asyncio
from typing import Any

from channels.db import database_sync_to_async

from audit.contracts import UserLoginLog
from common.core.ws.base import JsonActionWebsocket
from common.core.ws.presence import get_user_layer_group_name
from common.decorators import cached_method
from common.local import get_current_request
from common.utils import get_logger
from identity.contracts import (
    login_success,
    register_user_session,
    serialize_user_info,
    websocket_session_logout,
)

logger = get_logger(__name__)


@database_sync_to_async  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@cached_method()
def get_userinfo(user: Any) -> Any:
    return serialize_user_info(user)


@database_sync_to_async  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def websocket_login_success(user_obj: Any, channel_name: Any) -> None:
    request = get_current_request()
    request.channel_name = channel_name
    login_success(request, user_obj, UserLoginLog.LoginTypeChoices.WEBSOCKET)
    # 会话登记（UserSession）：WS 会话在线判定走 channel 存活，登记供在线列表
    # 统一数据源与会话管理使用；失败仅告警不影响 WS 接入（降级口径与登录态签发同源）
    try:
        register_user_session(request, user_obj, UserLoginLog.LoginTypeChoices.WEBSOCKET, channel_name=channel_name)
    except Exception:  # noqa: BLE001 会话管理属附加能力
        logger.warning("register websocket session failed", exc_info=True)


@database_sync_to_async  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def websocket_logout_success(channel_name: Any) -> None:
    websocket_session_logout(channel_name)


class MessageNotify(JsonActionWebsocket):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(args, kwargs)
        self.group_name = ""
        self.disconnected = True
        self.user: Any = None
        self.ws_session_registered = False

    def _valid_frame_data(self, action: Any, data: Any) -> bool:
        # 历史通道聊天动作沿用消息包校验口径：载荷必须是对象
        return not (action in ("chat_message", "chat_reaction", "chat_read") and not isinstance(data, dict))

    async def connect(self) -> None:
        self.user = self.scope["user"]
        if not self.is_authenticated():
            logger.error("message connect rejected: not authenticated")
            await self.reject(4401)
            return
        logger.info(f"{self.user} connect success")
        group_name = self.scope["url_route"]["kwargs"].get("group_name")
        username = self.scope["url_route"]["kwargs"].get("username")
        if username and group_name and username != self.user.username:  # 加入聊天室房间
            self.group_name = "message_system_default_0"
        else:  # 加入个人消息推送组
            self.group_name = get_user_layer_group_name(self.user.pk)
            await websocket_login_success(self.user, self.channel_name)
            self.ws_session_registered = True

        self.disconnected = False
        # Join room group
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code: Any) -> None:
        self.disconnected = True
        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
        if self.ws_session_registered:
            # 优雅断开：按 channel 置会话离线（异常残留由保留期清理兜底）
            try:
                await websocket_logout_success(self.channel_name)
            except Exception:  # noqa: BLE001
                logger.warning("websocket session logout failed", exc_info=True)

        logger.info(f"{self.user} disconnect")

    async def userinfo(self, event: Any) -> None:
        event["data"] = await get_userinfo(self.user)
        await self._send_base(event)

    async def chat_message(self, event: Any) -> None:
        await self._send_base(event)

    # Receive message from WebSocket
    async def receive_json(self, action: Any, data: Any, content: Any, **kwargs: Any) -> None:
        match action:
            case "chat_message":
                # 历史通道（ws/message）的聊天广播：无落库、无内容校验、无权限校验，
                # 且可向共享组注入任意帧。聊天室统一走 ws/chat，直接拒绝并断开。
                logger.warning("ws/message chat_message rejected (use ws/chat). user=%s", self.user.pk)
                await self.close()
                return

            case _:
                logger.error(f"action unknown. so close. {content}")
                await asyncio.sleep(3)
                await self.close()
