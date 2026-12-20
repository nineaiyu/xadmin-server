#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""元数据载荷缓存：读取 + 单飞重建（与 MagicCacheResponse 同范式）。

缓存窗口到期瞬间的并发未命中只让一个请求回源重建（其余在锁上排队，拿到锁后
二次检查复用首次结果）——元数据接口的冷缓存击穿是 P95 重尾的主因之一
（k6 20 VU 实测 fields 变体 p50 18.6ms / P95 106.7ms，重尾集中在窗口切换点）。

等锁超时（LockError）降级为直接重建：读缓存是优化、不是正确性要求，
不把争用升级为错误；builder 返回 None 表示构建失败，不回写缓存（失败不缓存）。

失效走版本号（:mod:`common.core.cache_version`）：条目值形如 ``(版本, 载荷)``，读取时与
当前版本一次 ``MGET`` 取回（仍是一轮往返），版本不等即未命中。历史上
``invalidate_metadata_payload_cache`` 按键枚举删除——字段授权 / 字典 / 标签 / 菜单模型的
每一次保存都扫描一遍整个键空间，往返数 = 键空间 ÷ 10，与失效面无关。

载荷键带格式前缀（:data:`PAYLOAD_KEY_PREFIX`）：与旧格式（裸载荷）的键名隔开，回滚到
旧版本时旧代码不会读到新格式条目（反之亦然），遗留条目等 TTL 自然过期。
"""

from collections.abc import Iterable
from typing import Any

from django.core.cache import cache
from redis.exceptions import LockError

from common.core.cache_version import bump_version_key, init_version
from common.utils import get_logger

logger = get_logger(__name__)

#: 单飞锁 TTL 与等锁上限（秒）：单次重建约数秒，30s 兜底避免异常残留死锁
METADATA_LOCK_TTL = 30
METADATA_LOCK_WAIT = 35
#: 载荷缓存键前缀（``metadata_cache_key`` 拼接；条目值 = ``(版本, 载荷)``）
PAYLOAD_KEY_PREFIX = "metadata_payload_v2_"
#: 载荷版本键（无 TTL；整族失效 = 自增）
METADATA_VERSION_KEY = "metadata_version"


def _is_current(entry: Any, version: int) -> bool:
    """条目是否属于当前版本（旧格式裸载荷、其它版本的条目都视为未命中）。"""
    return isinstance(entry, tuple) and len(entry) == 2 and entry[0] == version


def _coerce_version(raw_version: Any) -> int | None:
    try:
        return int(raw_version)
    except (TypeError, ValueError):
        return None


def _read_current(cache_keys: list[str]) -> tuple[dict[str, Any], int | None]:
    """一次 MGET 取「载荷条目 + 当前版本」；返回 ``(当前版本的命中子集, 当前版本)``。

    读失败或版本不可得时返回 ``(空, None)``：调用方回源重建且不回写（没有可标记的版本）。
    """
    if not cache_keys:
        return {}, None
    try:
        values = cache.get_many([*cache_keys, METADATA_VERSION_KEY])
    except Exception as exc:  # noqa: BLE001 缓存读取失败降级为回源
        logger.warning(f"metadata cache read_many failed, fallback to direct build. {exc}")
        return {}, None
    raw_version = values.get(METADATA_VERSION_KEY)
    version = init_version(METADATA_VERSION_KEY) if raw_version is None else _coerce_version(raw_version)
    if version is None:
        return {}, None
    hits: dict[str, Any] = {}
    for key in cache_keys:
        entry = values.get(key)
        if _is_current(entry, version):
            hits[key] = entry[1]
    return hits, version


def read_payloads(cache_keys: Iterable[str]) -> dict[str, Any]:
    """一次 MGET 取多段载荷，返回「缓存键 → 载荷」的命中子集（只含当前版本的条目）。

    列表首开经 ``with_meta=1`` 内联 search-columns / search-fields 两段载荷，
    它们各自是独立缓存键（用户 / ``?fields=`` / 应用凭证维度不同），逐键读取是两次
    Redis 往返；MGET 把往返压成一次，键与载荷结构都不变。缺键的段不出现在返回值里，
    由调用方按未命中处理（仍走各自的单飞重建）；读失败与 :func:`cached_payload`
    同口径降级为空命中，不把缓存基础设施故障升级为端点 500。
    """
    return _read_current(list(cache_keys))[0]


def invalidate_payloads() -> None:
    """整族失效载荷缓存：翻转版本（一次自增，开销与键空间大小无关）。"""
    bump_version_key(METADATA_VERSION_KEY)


def cached_payload(cache_key: str, timeout: int, builder: Any, bypass: bool = False) -> Any:
    """读取载荷缓存；未命中时单飞重建并回写。

    ``bypass=True``（`?no_cache=1`）跳过读写直接重建；``builder()`` 返回 None
    视为构建失败——不回写缓存（避免把失败态缓存成"成功但残缺"）。

    缓存后端不可用（无 ``lock()`` 的本地后端、连接抖动等）一律降级为直接重建：
    读缓存是优化而非正确性要求，不把缓存基础设施故障升级为元数据端点 500；
    ``builder()`` 自身的异常照常向上抛出（不吞、不重试，避免重复副作用）。
    """
    if bypass:
        return builder()
    hits, version = _read_current([cache_key])
    if cache_key in hits:
        return hits[cache_key]
    if version is None:
        return builder()
    try:
        lock = cache.lock(f"locker_{cache_key}", timeout=METADATA_LOCK_TTL, blocking_timeout=METADATA_LOCK_WAIT)
    except Exception as exc:  # noqa: BLE001 后端不支持锁（如本地内存缓存）：直接重建
        logger.warning(f"metadata cache lock unavailable, fallback to direct build. key:{cache_key}, {exc}")
        return builder()

    build_started = False
    try:
        with lock:
            hits, _ = _read_current([cache_key])  # 等待锁期间可能已有并发请求完成重建
            if cache_key in hits:
                return hits[cache_key]
            build_started = True
            result = builder()
            if result is not None:
                try:
                    # 用构建前读到的版本标记：构建期间若发生失效（版本已翻转），写回的条目
                    # 带旧版本，下次读取判为未命中——不会把失效前的构建结果留在当前版本
                    cache.set(cache_key, (version, result), timeout)
                except Exception as exc:  # noqa: BLE001 回写失败不影响本次响应
                    logger.warning(f"metadata cache write failed. key:{cache_key}, {exc}")
            return result
    except LockError:
        logger.warning(f"metadata cache lock timeout, fallback to direct build. key:{cache_key}")
        return builder()
    except Exception as exc:  # noqa: BLE001
        if build_started:
            raise  # builder 自身异常：原样上抛，避免二次构建
        logger.warning(f"metadata cache lock failed, fallback to direct build. key:{cache_key}, {exc}")
        return builder()
