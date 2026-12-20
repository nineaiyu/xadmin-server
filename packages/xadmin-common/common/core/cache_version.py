#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""缓存版本号：让「按键缓存」的失效退化为一次自增，不再按键枚举删除。

适用形态：缓存键或缓存值带版本，版本自增后旧条目立即不可达——正确性只依赖版本、
不依赖删除（旧条目等 TTL 回收，能定位时顺手删除）。``delete_pattern`` 是全键空间扫描，
往返数 = 键空间 ÷ 10，与失效面无关：受影响用户多、或引用数据保存频繁时是主要放大项。

版本键缺失时写入**不可复现的随机值**：固定初值（如 1）会让撤销前写入的同版本条目在
版本键被驱逐后重新可达（fail-open 方向）。缓存故障时读取方跳过缓存直算，翻转失败只告警。

事务中触发的翻转发生在提交之前：并发请求在「翻转之后、提交之前」重建缓存，会把未提交的
旧数据按新版本写回，没有第二次翻转就会一直生效到 TTL。:func:`bump_version_key` 因此在
事务内额外登记一次提交后翻转（见 :func:`run_after_commit`）。
"""

import secrets
from collections.abc import Callable

from django.core.cache import cache
from django.db import transaction

from common.utils import get_logger

__all__ = ("bump_version_key", "init_version", "random_version", "run_after_commit")

logger = get_logger(__name__)


def random_version() -> int:
    """随机版本取 53 位：Redis ``INCR`` 只接受 64 位有符号整数（128 位会直接报错），
    53 位同时是 JSON / JS 的无损整数上限。"""
    return secrets.randbits(53)


def init_version(key: str) -> int:
    """版本键缺失时写入随机初值；返回本次应采用的版本。

    写失败也返回该值：本次按它缓存，下次读取自然未命中。并发初始化时输掉 ``add`` 的一方
    会按自己的随机值缓存一轮，下一次读到真实版本后重建——只多一次构建，不放宽正确性。
    """
    version = random_version()
    try:
        cache.add(key, version, None)
    except Exception:  # noqa: BLE001 缓存写失败降级：本次按该随机值缓存，下次自然未命中
        logger.warning("init version failed. key:%s", key, exc_info=True)
    return version


def _bump_now(key: str) -> int | None:
    try:
        cache.add(key, random_version(), None)
        return int(cache.incr(key))
    except Exception:  # noqa: BLE001 自增失败（历史不可自增格式 / 后端限制）改走改写兜底
        # 自增失败（值是不可自增的历史格式、后端不支持 incr 等）：改写为新的随机值，
        # 旧条目同样全部不可达；不改写则失效静默失效（只剩 TTL）
        version = random_version()
        try:
            cache.set(key, version, None)
        except Exception:  # noqa: BLE001 缓存故障：版本未翻转，缓存按 TTL 自愈，必须可观测
            logger.error("bump version failed. key:%s", key, exc_info=True)
            return None
        logger.warning("version key rewritten because incr failed. key:%s", key, exc_info=True)
        return version


def run_after_commit(action: Callable[[], object]) -> None:
    """处于数据库事务中时登记为提交后回调；不在事务中则无需重复，直接返回。

    ``action`` 必须自带异常兜底：提交后回调抛出的异常会打断正在提交的调用方。
    """
    connection = transaction.get_connection()
    if connection.in_atomic_block:
        transaction.on_commit(action, using=connection.alias)


def bump_version_key(key: str) -> int | None:
    """版本键翻转：缺失时写随机初值再自增；返回新版本，缓存不可写返回 None（仅告警）。"""
    new_version = _bump_now(key)
    if new_version is not None:
        run_after_commit(lambda: _bump_now(key))
    return new_version
