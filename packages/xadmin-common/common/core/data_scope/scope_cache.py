#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据范围编译结果缓存（进程内、按授权池版本号键控）。

``get_filter_queryset`` 历史上每次调用都对授权池逐条规则重做「解析 → 拼 Q → SQL
预编译探测」，缓存里存的是原始规则行而不是编译结果：一次 18 条规则的授权池约
2.7ms 纯 CPU，每请求必付，含主管 / 部门管理员类规则时还要额外查库。

编译结果只取决于「授权池版本号 × 用户上下文 × 菜单范围 × 目标模型」，全部进了缓存键：

- 授权池版本号（``filter._grants_cache_version``）在授权规则 / 部门 / 用户或部门-授权
  关系变更时自增，版本翻转后旧条目自然不可达；
- 用户上下文取主键、部门主键（运行期取值类型按这两项 + 部门树解析）。

进程内缓存不跨进程共享、不序列化 Q；多 worker 各自预热一次。条目有上限，超出按 LRU
淘汰，防止高基数键（用户 × 菜单 × 模型）无界增长。
"""

from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import Any

__all__ = ("clear_scope_cache", "get_or_compile")

#: 条目上限：键维度 = 用户 × 菜单上下文 × 模型 × 版本；超出按最久未使用淘汰
_MAX_ENTRIES = 2048

_entries: OrderedDict[Hashable, Any] = OrderedDict()


def get_or_compile(key: Hashable, builder: Callable[[], Any]) -> Any:
    """按 key 取编译结果，未命中时调用 ``builder`` 并写入。"""
    entry = _entries.get(key)
    if entry is not None:
        _entries.move_to_end(key)
        return entry
    value = builder()
    if value is not None:
        _entries[key] = value
        while len(_entries) > _MAX_ENTRIES:
            _entries.popitem(last=False)
    return value


def clear_scope_cache() -> None:
    """清空进程内编译结果（测试 / 诊断用；正常运行依赖版本号自然失效）。"""
    _entries.clear()
