#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""频道层在线态 / 会话登出 / 站内信推送的通用原语（内核能力，不依赖业务 app）。

在线态与用户推送组属于「登录会话 / 身份在线」的内核语义：由 channel layer 心跳与
个人推送组编排，与聊天室业务无关。消息包（聊天室）与内核各域共用本模块的同一组
函数对象；`message.ws.utils` 作为同源再导出保留兼容入口。
"""

import asyncio
import uuid
from collections.abc import Iterable
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from common.cache.storage import WebSocketMsgResultCache
from common.settings_contract import kernel_required_setting

channel_layer = get_channel_layer()

# 在线信息快照缓存时长（秒）。在线列表接口与推送共用同一份快照，
# 避免多端同时刷新/推送时重复做在线统计。
ONLINE_INFO_CACHE_TTL = 5
ONLINE_INFO_CACHE_KEY = "online_info_snapshot"
# 在线 channel 明细快照（user_pk -> [channel]）：用户列表「在线数」等展示字段与非
# 实时动作共用；强制下线等需要实时明细的动作走 use_snapshot=False 直查。
ONLINE_LAYERS_CACHE_KEY = "online_layers_snapshot"


def parse_online_user_pk(group: Any) -> Any:
    """从个人消息推送组名中解析用户 pk，非法组名返回 None（不再混入 pk=0）。"""
    prefix = f"{kernel_required_setting('CACHE_KEY_TEMPLATE').get('websocket_group_key')}_"
    if group and group.startswith(prefix):
        tail = group[len(prefix) :]
        if tail.isdigit():
            return int(tail)
    return None


def get_user_layer_group_name(user_pk: Any) -> Any:
    return f"{kernel_required_setting('CACHE_KEY_TEMPLATE').get('websocket_group_key')}_{user_pk}"


@async_to_sync
async def get_online_info() -> Any:
    """在线用户与 channel 列表。

    优先走反向索引 online:users（一条 ZRANGEBYSCORE）+ 批量 pipeline 取
    各组 channel，不再 SCAN 全库 + 逐 group 串行往返；结果整体缓存为快照。
    反向索引为空时（Redis 重启后首个心跳尚未到来的窗口）回退到 get_groups 重建。
    """
    snapshot = cache.get(ONLINE_INFO_CACHE_KEY)
    if snapshot is not None:
        return snapshot

    online_user_pks = []
    groups = []
    if hasattr(channel_layer, "get_online_user_pks"):
        online_user_pks = await channel_layer.get_online_user_pks()
        groups = [get_user_layer_group_name(pk) for pk in online_user_pks]
    if not groups:
        groups = await channel_layer.get_groups()
        online_user_pks = [pk for pk in (parse_online_user_pk(g) for g in groups) if pk is not None]
        online_user_pks.sort()

    if hasattr(channel_layer, "get_layers_for_groups"):
        by_group = await channel_layer.get_layers_for_groups(groups)
    else:
        by_group = {group: await get_layers_form_group(group) for group in groups}
    online_user_sockets = [channel for group in groups for channel in by_group.get(group, [])]

    result = (online_user_pks, online_user_sockets)
    cache.set(ONLINE_INFO_CACHE_KEY, result, ONLINE_INFO_CACHE_TTL)
    return result


async def get_layers_form_group(group: Any) -> Any:
    return await channel_layer.get_layers(group)


async def layers_for_groups(groups: Any) -> Any:
    """批量取多组 channel（不支持批量接口的实现回退逐组）。

    get_layers_for_groups 按节点归并 pipeline，单 Redis 部署下整个请求一次往返。
    """
    if hasattr(channel_layer, "get_layers_for_groups"):
        return await channel_layer.get_layers_for_groups(groups)
    return {group: await get_layers_form_group(group) for group in groups}


async def query_online_users_layers(pks: Any) -> Any:
    """实时查询多个用户的在线 channel layers（一次同步桥接完成全部查询）。"""
    groups = [get_user_layer_group_name(user_pk) for user_pk in pks]
    layers = await layers_for_groups(groups)
    return {user_pk: layers.get(group, []) for user_pk, group in zip(pks, groups, strict=True)}


@async_to_sync
async def build_online_layers_snapshot() -> Any:
    """全量在线用户的 channel 明细快照（user_pk -> [channel]）。

    与在线列表页的快照（``get_online_info``）同源：先走反向索引 ``online:users``
    一条 ZRANGEBYSCORE 取在线 pk，再一次批量 pipeline 取各组 channel；反向索引为空
    （Redis 重启后首个心跳尚未到来的窗口）时回退 ``get_groups`` 重建。结果整体缓存
    （5s TTL），把「每个列表请求各查一次 ZSET 管道」摊薄为 5 秒一次。
    """
    pks = []
    if hasattr(channel_layer, "get_online_user_pks"):
        pks = await channel_layer.get_online_user_pks()
    groups = [get_user_layer_group_name(pk) for pk in pks]
    if not groups:
        groups = await channel_layer.get_groups()
        pks = sorted(pk for pk in (parse_online_user_pk(g) for g in groups) if pk is not None)
    if not groups:
        return {}
    by_group = await layers_for_groups(groups)
    return {pk: by_group.get(group, []) for pk, group in zip(pks, groups, strict=True)}


def get_online_users_layers(user_pks: Iterable[Any], *, use_snapshot: bool = True) -> dict[Any, list[str]]:
    """批量获取多个用户的在线 channel layers，user_pk 自动去重。

    - ``use_snapshot=True``（默认，展示口径）：优先读 5s 快照（与在线列表页/聊天在线态
      同一份心跳口径），未命中时重建快照。用户列表「在线数」、登录日志「在线态」这类
      展示字段不需要心跳级实时性，快照把每请求一次的 ZSET 管道查询摊薄到 5 秒一次；
    - ``use_snapshot=False``（动作口径）：强制实时查询——强制下线/登出踢连接必须拿到
      当前真实 channel 列表，不能吃快照延迟。
    """
    pks = list(dict.fromkeys(user_pks))
    if not pks:
        return {}
    if not use_snapshot:
        layers: dict[Any, list[str]] = async_to_sync(query_online_users_layers)(pks)
        return layers
    snapshot = cache.get(ONLINE_LAYERS_CACHE_KEY)
    if snapshot is None:
        snapshot = build_online_layers_snapshot()
        cache.set(ONLINE_LAYERS_CACHE_KEY, snapshot, ONLINE_INFO_CACHE_TTL)
    return {user_pk: snapshot.get(user_pk, []) for user_pk in pks}


@async_to_sync
async def get_online_users() -> Any:
    """在线用户 pk 列表（反向索引一条命令，SCAN 仅作降级路径）"""
    if hasattr(channel_layer, "get_online_user_pks"):
        online_user_pks = await channel_layer.get_online_user_pks()
        if online_user_pks:
            return online_user_pks
    return [pk for pk in (parse_online_user_pk(g) for g in await channel_layer.get_groups()) if pk is not None]


async def async_push_layer_message(
    channel_name: str, message: dict[str, Any], message_type: Any = "push_message"
) -> None:
    await channel_layer.send(channel_name, {"type": message_type, "data": message})


@async_to_sync
async def send_logout_msg(user_pk: str | int, channel_names: list[str] | None = None) -> bool:
    """向用户在线 channel 推送 logout 并逐个退组；返回是否命中至少一个在线 channel。

    显式传入的 channel 名先与用户推送组的存活 channel 求交集：会话已下线的
    channel 不再在组内，跳过投递并计为未命中（对已断开的 channel 发送本就是
    静默丢弃）。调用方可据返回值区分「已踢下线」与「会话本就不在线」，避免
    对同一会话的重复强退静默伪装成成功。
    """
    group_name = get_user_layer_group_name(user_pk)
    if not channel_names:
        channel_names = await get_layers_form_group(group_name)
    else:
        group_channels = set(await get_layers_form_group(group_name))
        channel_names = [name for name in channel_names if name in group_channels]
    for channel_name in channel_names:
        await async_push_layer_message(channel_name, {"message_type": "logout"})
        await channel_layer.group_discard(group_name, channel_name)
    return bool(channel_names)


@async_to_sync
async def batch_send_logout_msg(layers_by_user: dict[str, Any]) -> None:
    """批量向多个用户的在线 channel 推送 logout 并退组。

    入参为 ``get_online_users_layers`` 的返回（user_pk -> [channel]）；逐 channel
    send + group_discard 与 ``send_logout_msg`` 同语义，仅把逐用户各一次的同步
    桥接合并为整批一次（批量踢线的桥接开销从 O(用户数) 降到 O(1)）。
    """
    for user_pk, channel_names in layers_by_user.items():
        if not channel_names:
            continue
        group_name = get_user_layer_group_name(user_pk)
        for channel_name in channel_names:
            await async_push_layer_message(channel_name, {"message_type": "logout"})
            await channel_layer.group_discard(group_name, channel_name)


async def async_push_message(user_pk: str | int, message: dict[str, Any], message_type: Any = "push_message") -> None:
    await channel_layer.group_send(get_user_layer_group_name(user_pk), {"type": message_type, "data": message})


async def async_push_messages(user_pks: Any, message: dict[str, Any], message_type: Any = "push_message") -> None:
    """批量推送。整批收进一个 async 函数，只做一次同步桥接；
    message 仅序列化一次，不再对每个用户做 json.loads(json.dumps(...)) 深拷贝。"""
    for user_pk in dict.fromkeys(user_pks):
        await async_push_message(user_pk, message, message_type)


@async_to_sync
async def push_messages(user_pks: Any, message: dict[str, Any], message_type: Any = "push_message") -> None:
    await async_push_messages(user_pks, message, message_type)


@async_to_sync
async def push_message(user_pk: str | int, message: dict[str, Any], message_type: Any = "push_message") -> Any:
    return await async_push_message(user_pk, message, message_type)


async def wait_for_mid_result(mid: Any) -> Any:
    mid_cache = WebSocketMsgResultCache(mid)
    while True:
        if result := mid_cache.get_storage_cache():
            mid_cache.del_storage_cache()
            return result
        await asyncio.sleep(0.3)


def set_mid_result_to_cache(mid: Any, content: Any, timeout: Any = 10) -> None:
    WebSocketMsgResultCache(mid).set_storage_cache(content, timeout)


@async_to_sync
async def push_message_and_wait_result(
    channel_name: str, message: dict[str, Any], message_type: Any = "push_message", mid: Any = None, timeout: Any = 5
) -> Any:
    """
    客户端返回结果必须和发送的mid一致，否则拿不到数据
    """
    if mid is None:
        mid = uuid.uuid4().hex
    await channel_layer.send(channel_name, {"type": message_type, "data": message, "mid": mid})
    try:
        return await asyncio.wait_for(wait_for_mid_result(mid), timeout=timeout)
    except TimeoutError:
        raise TimeoutError(_("Wait for result timeout")) from None


__all__ = [
    "ONLINE_INFO_CACHE_KEY",
    "ONLINE_INFO_CACHE_TTL",
    "ONLINE_LAYERS_CACHE_KEY",
    "async_push_layer_message",
    "async_push_message",
    "async_push_messages",
    "batch_send_logout_msg",
    "build_online_layers_snapshot",
    "channel_layer",
    "get_layers_form_group",
    "get_online_info",
    "get_online_users",
    "get_online_users_layers",
    "get_user_layer_group_name",
    "layers_for_groups",
    "parse_online_user_pk",
    "push_message",
    "push_message_and_wait_result",
    "push_messages",
    "query_online_users_layers",
    "send_logout_msg",
    "set_mid_result_to_cache",
    "wait_for_mid_result",
]
