#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : utils
# author : ly_13
# date : 3/6/2024
"""聊天室频道组与房间广播工具。

在线态 / 会话登出 / 站内信推送等通用频道层原语已下沉
``common.core.ws.presence``（内核能力，与聊天室无关）；本模块保留聊天室专属的分组常量
与房间广播，并把通用原语透明再导出（读写属性仍落在内核模块，既有引用与补丁路径不变）。
"""

import sys
import types
from typing import Any

from asgiref.sync import async_to_sync

from common.core.ws import presence as _presence

# 聊天室通道分组（channel layer 命名空间，非 cache 键）：
# - 公共聊天室广播组：全站单例；
# - 用户聊天组：私聊/AI 消息与未读红点定向推送（多端同步）。
# 命名刻意避开 websocket_group_ 前缀：在线索引只认个人推送组，聊天连接不参与在线计数。
CHAT_PUBLIC_GROUP = "chat_room_public"
CHAT_USER_GROUP_PREFIX = "chat_user"


def get_public_chat_group_name() -> str:
    return CHAT_PUBLIC_GROUP


def get_chat_user_group_name(user_pk: Any) -> str:
    return f"{CHAT_USER_GROUP_PREFIX}_{user_pk}"


async def async_push_chat_message(room_pks: Any, payload: dict[str, Any], message_type: Any = "chat_message") -> None:
    """把聊天帧推给若干用户的聊天连接（多端同步；公共房间由调用方走公共组）。"""
    for user_pk in dict.fromkeys(room_pks):
        await _presence.channel_layer.group_send(
            get_chat_user_group_name(user_pk), {"type": message_type, "data": payload}
        )


def room_event_groups(room: Any) -> list[str]:
    """房间事件目标组（聊天室拓扑的唯一口径，同步 DB 查询）。

    - 公共聊天室 → 公共广播组（全员在线连接）；
    - 私聊 / AI → 成员各自的聊天组（多端同步）。
    """
    from message.models import ChatRoom, ChatRoomMember

    if room.room_type == ChatRoom.RoomType.PUBLIC:
        return [CHAT_PUBLIC_GROUP]
    return [
        get_chat_user_group_name(user_pk)
        for user_pk in ChatRoomMember.objects.filter(room=room).values_list("user_id", flat=True)
    ]


async def _async_group_broadcast(groups: Any, payload: dict[str, Any], message_type: str) -> None:
    for group in dict.fromkeys(groups):
        await _presence.channel_layer.group_send(group, {"type": message_type, "data": payload})


def push_room_event(room: Any, payload: dict[str, Any], message_type: Any = "chat_message") -> None:
    """REST 侧同步广播入口（撤回 / AI 回复）。

    先在同步上下文解析目标组，再做一次异步投递：不能把 DB 查询放进
    `async_to_sync` 包裹的协程里（Django 会抛 SynchronousOnlyOperation）。
    """
    async_to_sync(_async_group_broadcast)(room_event_groups(room), payload, message_type)


def broadcast_message_recall(message: Any, operator_pk: Any) -> dict[str, Any]:
    """向房间广播撤回事件（双方/多端同步），返回广播载荷（REST 响应 data 复用）。

    撤回事件的载荷形状是 WS/REST 共同契约；房间不存在（已解散）只落静默。
    """
    from message.models import ChatRoom

    room = ChatRoom.objects.filter(pk=message.room_id).first()
    payload = {
        "message_id": message.pk,
        "id": message.pk,
        "room_id": message.room_id,
        "operator_pk": operator_pk,
    }
    if room is not None:
        push_room_event(room, payload, message_type="chat_recall")
    return payload


_SHARED_ATTRS = frozenset(_presence.__all__)


def __getattr__(name: str) -> Any:
    """通用在线态 / 推送原语经内核模块解析（对象同源，不复制实现）。"""
    if name in _SHARED_ATTRS:
        return getattr(_presence, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_SHARED_ATTRS))


class _PresenceProxyModule(types.ModuleType):
    """兼容旧补丁路径：对共享原语的属性写入透传到内核 ``presence`` 模块。"""

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _SHARED_ATTRS:
            setattr(_presence, name, value)
        else:
            super().__setattr__(name, value)


sys.modules[__name__].__class__ = _PresenceProxyModule
