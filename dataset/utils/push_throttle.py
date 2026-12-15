#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""beat 推送节流：一次 Redis 往返完成「节流判定 + 原子占位 + 时间戳」。

大屏 / 仪表盘的 beat 扫描原先逐屏走三次缓存调用（GET 判 due → ADD 占位 → SET 时间戳），
往返次数随屏数线性叠加。本模块把三步收进一条 Lua 脚本（``EVAL`` 单次往返），与三步
版本逐项等价：

- 时间戳键存在且 age < 节流周期 → 本轮跳过（脏值视同未推送，与 Python 侧同口径）；
- 占位键 ``SET NX EX 周期``：并发扫描 / 双 beat 只有一个赢者，落选者不写时间戳；
- 赢家同时写时间戳键（TTL 覆盖观测窗口），既有观测读到的仍是 int epoch 秒；
- 离屏不落键由调用方保证：先查在线连接，无人在线时不进入本轮占位。

缓存后端不支持 Lua（非 Redis 后端、无底层客户端或客户端无 ``eval``）时回退三步旧
路径（``push_due`` → ``cache.add`` → ``mark_pushed``），语义不变，仅多两次往返。
"""

import time
from typing import Any

from common.utils import get_logger

logger = get_logger(__name__)

#: 「节流判定 + 占位 + 时间戳」原子脚本。
#: KEYS = [占位键, 时间戳键]；ARGV = [now(epoch 秒), 节流周期(秒), 时间戳 TTL(秒)]。
#: 返回 1 = 本轮赢得推送权（时间戳已推进）；0 = 窗口内或并发落选。
_CLAIM_SCRIPT = """
local last = redis.call('GET', KEYS[2])
if last then
  local last_ts = tonumber(last)
  if last_ts and (tonumber(ARGV[1]) - last_ts) < tonumber(ARGV[2]) then
    return 0
  end
end
if not redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', ARGV[2]) then
  return 0
end
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[3])
return 1
"""


def push_due(ts_key: str, interval: int, now: Any = None) -> bool:
    """节流判定：时间戳键存在且未满一个节流周期则未到期（脏值视同未推送）。"""
    from django.core.cache import cache

    moment = int(now if now is not None else time.time())
    last = cache.get(ts_key)
    if last:
        try:
            if moment - int(last) < int(interval):
                return False
        except (TypeError, ValueError):
            pass
    return True


def mark_pushed(ts_key: str, ts_ttl: int, now: Any = None) -> None:
    """记录推送时刻（离屏不落键：观众上线后能尽快收到首帧）。"""
    from django.core.cache import cache

    cache.set(ts_key, int(now if now is not None else time.time()), int(ts_ttl))


def claim_push(claim_key: str, ts_key: str, interval: int, ts_ttl: int, now: Any = None) -> bool:
    """抢占一轮 beat 推送：判定 + 占位 + 时间戳一次往返完成。

    True = 本轮由本次调用负责广播（时间戳已推进）；False = 节流窗口内或并发落选。
    """
    moment = int(now if now is not None else time.time())
    claimed = _claim_atomic(claim_key, ts_key, int(interval), int(ts_ttl), moment)
    if claimed is not None:
        return claimed
    return _claim_legacy(claim_key, ts_key, int(interval), int(ts_ttl), moment)


def _claim_atomic(claim_key: str, ts_key: str, interval: int, ts_ttl: int, moment: int) -> bool | None:
    """单次 ``EVAL`` 完成三步；缓存后端不支持原子脚本时返回 None（调用方走回退路径）。"""
    pair = _redis_pair()
    if pair is None:
        return None
    client, raw = pair
    keys = [client.make_key(claim_key), client.make_key(ts_key)]
    try:
        reply = raw.eval(_CLAIM_SCRIPT, len(keys), *keys, moment, interval, ts_ttl)
    except Exception:  # noqa: BLE001 缓存不可用：fail-open 语义是「本轮不推送」，与 IGNORE_EXCEPTIONS 同口径
        logger.debug("data push claim failed, skip this round", exc_info=True)
        return False
    return bool(int(reply or 0))


def _claim_legacy(claim_key: str, ts_key: str, interval: int, ts_ttl: int, moment: int) -> bool:
    """回退路径（三步调用）：判 due → 占位 → 时间戳，语义与原子路径一致。"""
    from django.core.cache import cache

    if not push_due(ts_key, interval, moment):
        return False
    if not cache.add(claim_key, moment, interval):
        return False
    cache.set(ts_key, moment, ts_ttl)
    return True


def _redis_pair() -> tuple[Any, Any] | None:
    """取缓存后端的底层 redis 客户端（django-redis）；非 Redis 后端 / 无 Lua 返回 None。"""
    from django.core.cache import caches

    backend = caches["default"]
    client = getattr(backend, "client", None)
    if client is None or not hasattr(client, "get_client") or not hasattr(client, "make_key"):
        return None
    try:
        raw = client.get_client(write=True)
    except Exception:  # noqa: BLE001 连接不可用：交由回退路径按缓存自身语义（IGNORE_EXCEPTIONS）处理
        return None
    if not hasattr(raw, "eval"):
        return None
    return client, raw
