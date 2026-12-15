#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""数据集白名单 / 字段权限的解析级 memo：请求级容器 + 整帧聚合作用域。

口径与消费方：

- HTTP 链路：容器挂当前请求对象（``_dataset_whitelist_memo``），随请求销毁，
  跨请求零残留；
- WS 推送（大屏 / 仪表盘）：没有 HTTP 请求对象，``get_current_request()`` 为 None，
  由整帧聚合方开启 ``frame_memo_scope`` 提供帧级容器——同帧 M 张卡各自重查模型
  白名单与字段权限会让查询量随卡片数线性放大，远高于取数本身的成本；
- 两者都没有（Celery 定时报表、管理命令、测试直调）：不缓存，行为与改造前一致。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

#: 整帧聚合的 memo 容器（无请求对象时的替代载体），由 ``frame_memo_scope`` 开启与销毁
_FRAME_MEMO: ContextVar[dict[Any, Any] | None] = ContextVar("dataset_frame_memo", default=None)


def request_memo(key: Any, loader: Any) -> Any:
    """请求级 / 帧级 memo：白名单与字段权限在同一请求（或同一次整帧聚合）内不变。

    帧级容器按线程 / 异步任务隔离、随作用域退出销毁：跨帧、跨用户零残留。
    """
    from server.utils import get_current_request

    request = get_current_request()
    if request is not None:
        store = getattr(request, "_dataset_whitelist_memo", None)
        if store is None:
            store = {}
            request._dataset_whitelist_memo = store
        return _memo_value(store, key, loader)
    frame_store = _FRAME_MEMO.get()
    if frame_store is None:
        return loader()
    return _memo_value(frame_store, key, loader)


def _memo_value(store: dict[Any, Any], key: Any, loader: Any) -> Any:
    """容器内取值：未命中才执行 loader（同一 key 只解析一次）。"""
    if key not in store:
        store[key] = loader()
    return store[key]


@contextmanager
def frame_memo_scope() -> Iterator[None]:
    """整帧聚合作用域：帧内白名单 / 字段权限只解析一次，不随卡片数放大查询。

    嵌套调用沿用最外层容器（内层不重复解析，也不会提前释放外层结果）。
    """
    if _FRAME_MEMO.get() is not None:
        yield
        return
    token = _FRAME_MEMO.set({})
    try:
        yield
    finally:
        _FRAME_MEMO.reset(token)
