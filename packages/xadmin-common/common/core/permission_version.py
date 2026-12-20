#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""权限版本号：让按用户缓存的权限数据随版本翻转，失效退化为一次自增。

两级版本：

- 全局版本（``perm_global_version``）：菜单 / 字段授权 / 模块裁剪等影响全员的变更；
- 用户版本（``perm_user_version_{pk}``）：角色成员、部门归属、登出等只影响本人的变更。

按用户缓存的权限数据（权限束、路由快照）缓存键形如 ``…_{pk}_u{用户版本}g{全局版本}``。
版本自增后旧条目立即不可达，不需要按键枚举删除，更不需要 ``delete_pattern`` 全键空间
扫描（历史上按受影响用户逐个扫描，成本 = 用户数 × 键空间）。旧条目在能定位时顺手删除
（登记的键构造器），定位不到也只是等 TTL 回收——正确性只依赖版本，不依赖删除。
版本初值 / 自增 / 故障降级口径见 :mod:`common.core.cache_version`。
"""

from collections.abc import Callable, Iterable
from itertools import batched
from typing import Any

from django.core.cache import cache

from common.core.cache_version import bump_version_key, init_version, random_version, run_after_commit
from common.local import get_current_request
from common.utils import get_logger

logger = get_logger(__name__)

# 显式公开面：内核严格类型口径（no_implicit_reexport）下再导出必须经 __all__ 声明
__all__ = (
    "GLOBAL_VERSION_KEY",
    "USER_VERSION_KEY_PREFIX",
    "bump_global_version",
    "bump_user_versions",
    "register_user_scoped_key",
    "signature",
)

#: 全局权限版本键（无 TTL；值为整数）
GLOBAL_VERSION_KEY = "perm_global_version"
#: 用户权限版本键前缀（完整键 = 前缀 + 用户主键；无 TTL）
USER_VERSION_KEY_PREFIX = "perm_user_version_"

# 批量翻转的批大小：MGET / 管线 / DEL 各一轮往返
_FLIP_BATCH_SIZE = 500
# 请求级签名缓存属性：同一请求内多次读权限只读一次版本
_SIGNATURE_ATTR = "_permission_version_signature"

#: 按用户缓存条目的键构造器：(用户主键, 旧签名) → 完整缓存键（含 magic_cache_* 前缀）
_USER_SCOPED_KEY_BUILDERS: list[Callable[[Any, str], str]] = []


def _user_version_key(user_pk: Any) -> str:
    return f"{USER_VERSION_KEY_PREFIX}{user_pk}"


def _drop_request_signature() -> None:
    """版本翻转后清掉当前请求的签名缓存（本请求后续读取必须看到新版本）。"""
    request = get_current_request()
    if request is not None:
        try:
            setattr(request, _SIGNATURE_ATTR, None)
        except Exception:  # noqa: BLE001 只读 request 对象兜底：退化为每次重读版本
            pass


def signature(user_pk: Any) -> str | None:
    """用户当前权限版本签名（``u{用户版本}g{全局版本}``）；缓存不可读返回 None。

    同一请求内按用户缓存（请求对象与请求同生命周期）；无请求上下文时每次读版本。
    """
    request = get_current_request()
    memo: tuple[Any, str] | None = getattr(request, _SIGNATURE_ATTR, None) if request is not None else None
    if memo is not None and memo[0] == user_pk:
        return memo[1]
    user_key = _user_version_key(user_pk)
    try:
        values = cache.get_many((GLOBAL_VERSION_KEY, user_key))
    except Exception:  # noqa: BLE001 版本读取异常：不缓存直算（权限结果不受影响）
        logger.warning("read permission version failed. user:%s", user_pk, exc_info=True)
        return None
    global_version = values.get(GLOBAL_VERSION_KEY)
    if global_version is None:
        global_version = init_version(GLOBAL_VERSION_KEY)
    user_version = values.get(user_key)
    if user_version is None:
        user_version = init_version(user_key)
    result = f"u{int(user_version)}g{int(global_version)}"
    if request is not None:
        try:
            setattr(request, _SIGNATURE_ATTR, (user_pk, result))
        except Exception:  # noqa: BLE001 只读 request 对象兜底：退化为每次读版本
            pass
    return result


def bump_global_version() -> int | None:
    """全局版本自增；返回新版本（缓存不可写返回 None，仅告警）。"""
    new_version = bump_version_key(GLOBAL_VERSION_KEY)
    if new_version is not None:
        _drop_request_signature()
    return new_version


def register_user_scoped_key(builder: Callable[[Any, str], str]) -> None:
    """登记「按用户缓存条目」的键构造器，用户版本翻转时据此顺手删除旧条目。"""
    if builder not in _USER_SCOPED_KEY_BUILDERS:
        _USER_SCOPED_KEY_BUILDERS.append(builder)


def _stale_keys(user_pks: list[Any], current: dict[str, Any]) -> list[str]:
    """旧版本条目的完整缓存键；版本读取失败（空结果）时无法定位，交给 TTL。"""
    global_version = current.get(GLOBAL_VERSION_KEY)
    if global_version is None:
        return []
    stale: list[str] = []
    for user_pk in user_pks:
        old_user_version = current.get(_user_version_key(user_pk))
        if old_user_version is None:
            continue
        old_signature = f"u{int(old_user_version)}g{int(global_version)}"
        stale.extend(builder(user_pk, old_signature) for builder in _USER_SCOPED_KEY_BUILDERS)
    return stale


def _flip_keys(keys: list[str]) -> None:
    """版本键原子自增（一轮管线）；键缺失时先写随机初值（避免固定初值让旧快照重新可达）。"""
    client_backend = getattr(cache, "client", None)
    raw_client = client_backend.get_client(write=True) if client_backend is not None else None
    if raw_client is not None:
        try:
            pipeline = raw_client.pipeline(transaction=True)
            for key in keys:
                full_key = cache.make_key(key)
                pipeline.set(full_key, random_version(), nx=True)
                pipeline.incr(full_key)
            pipeline.execute()
            return
        except Exception:  # noqa: BLE001 管线是一个事务，任一键不可自增即整体失败：退化为逐键（自带改写兜底）
            logger.warning(
                "batch flip permission versions failed, fallback to per-key. keys:%s", len(keys), exc_info=True
            )
    # 非 django-redis 后端（本地内存缓存等），或管线失败：逐键翻转
    for key in keys:
        bump_version_key(key)


def _flip_batch(user_pks: list[Any]) -> None:
    keys = [_user_version_key(user_pk) for user_pk in user_pks]
    stale = _stale_keys(user_pks, cache.get_many((GLOBAL_VERSION_KEY, *keys)))
    _flip_keys(keys)
    if stale:
        cache.delete_many(stale)


def _flip_all(user_pks: list[Any], batch_size: int) -> bool:
    """逐批翻转并清理旧条目；返回是否全部成功（失败只告警：缓存按 TTL 自愈）。"""
    try:
        for batch in batched(user_pks, max(batch_size, 1), strict=False):
            _flip_batch(list(batch))
    except Exception:  # noqa: BLE001 Redis 故障：版本未翻转，缓存按 TTL 自愈，必须可观测
        logger.error("bump user permission versions failed. users:%s", len(user_pks), exc_info=True)
        return False
    _drop_request_signature()
    return True


def bump_user_versions(user_pks: Iterable[Any], batch_size: int = _FLIP_BATCH_SIZE) -> int:
    """批量翻转用户版本并清理旧条目；返回翻转的用户数（往返次数 = 批数 × 3，与用户数无关）。

    处于数据库事务中时，提交后再翻转一次：收口「翻转之后、提交之前」并发重建写入的
    未提交旧授权（见 :func:`common.core.cache_version.run_after_commit`）。
    """
    pks = list(dict.fromkeys(user_pk for user_pk in user_pks if user_pk is not None))
    if not pks:
        return 0
    if not _flip_all(pks, batch_size):
        return 0
    run_after_commit(lambda: _flip_all(pks, batch_size))
    return len(pks)
