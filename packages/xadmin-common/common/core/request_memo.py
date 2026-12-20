#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""请求级 memo：同一请求（或同一线程的同一上下文对象）内按 key 只解析一次。

权限链路上多处消费同一份解析结果（权限束被接口鉴权 / 字段权限 / 路由各读一次，
数据范围被过滤后端与写侧校验各算一次）。把「算一次、多处用」收敛到本模块，避免各处
手写 ``request._xxx`` 属性。无请求上下文（管理命令 / Celery / 单测直调）时直接调用
loader，不做任何缓存。

key 必须包含全部影响结果的输入维度；需要「变更后立即重算」的场景把版本号折进 key
（见 ``common.core.permission_version.signature``），不依赖清理 memo。
"""

from collections.abc import Callable, Hashable
from typing import Any

from common.local import get_current_request

__all__ = ("clear_request_memo", "request_memo")

# 请求对象上的 memo 容器属性
_MEMO_ATTR = "_kernel_request_memo"


def _memo_store(request: Any) -> dict[Hashable, Any] | None:
    """请求上的 memo 容器；只读 request 对象（无法写属性）返回 None。"""
    store: dict[Hashable, Any] | None = getattr(request, _MEMO_ATTR, None)
    if store is not None:
        return store
    try:
        store = {}
        setattr(request, _MEMO_ATTR, store)
    except Exception:  # noqa: BLE001 自定义 request 禁止写属性：退化为不 memo
        return None
    return store


def request_memo(key: Hashable, loader: Callable[[], Any]) -> Any:
    """请求内按 key 只调用一次 ``loader``；无请求上下文时直接调用。"""
    request = get_current_request()
    if request is None:
        return loader()
    store = _memo_store(request)
    if store is None:
        return loader()
    if key not in store:
        store[key] = loader()
    return store[key]


def clear_request_memo() -> None:
    """清空当前请求的全部 memo（请求内发生了会改变解析结果的写入时调用）。"""
    request = get_current_request()
    if request is not None:
        _memo_store_drop(request)


def _memo_store_drop(request: Any) -> None:
    try:
        setattr(request, _MEMO_ATTR, {})
    except Exception:  # noqa: BLE001 只读 request 对象兜底：退化为不 memo
        pass
