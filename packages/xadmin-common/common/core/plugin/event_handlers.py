#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件事件订阅的沙箱代理与 ``on_event`` 混入（``PluginContext`` 的事件订阅面）.

进程内（``inprocess``）插件的 ``on_event`` 不再把插件函数裸登记进全局事件表：登记的是
:func:`sandboxed_event_handler` 生成的代理，处理器经 ``PluginContext.execute`` 在插件沙箱
（超时 / 并发上限 / 熔断）与**插件权限作用域**内执行，发布方同步等待结果或超时。沙箱失败
（异常 / 超时 / 并发拒绝 / 熔断）由代理转成 :class:`EventHandlerFailed` 交给事件内核：计为
该订阅方失败、不穿透发布方，出箱按「至少一次」重试。

子进程（``subprocess``）模式的事件处理器是持久 worker 代理，已在独立进程内执行并受 RPC
超时约束，且 worker 的重入保护依赖同一宿主线程调用：原样登记、只补稳定身份。

两种处理器都带跨进程一致的稳定身份 ``<包 id>:<qualname>[@<代码首行号>]``（出箱按订阅方
去重的键）；沙箱代理保留原处理器的名称与属性（子进程 worker 代理据此查找 / 替换），事件
内核把代理与原处理器视为同一订阅方（重复登记 fail-fast、以任一方撤销均可命中）。

注意：进程内处理器在沙箱工作线程执行，不在发布方线程与数据库事务内——处理器内的写库
不随发布方事务回滚；处理器不应回调发布方已持锁的插件管理器接口（等待超时即计失败）。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, cast

from common.core.events import (
    HANDLER_ID_ATTR,
    HANDLER_TARGET_ATTR,
    register_event_handler,
    unregister_event_handler,
)
from common.core.plugin.permissions import EVENT_SUBSCRIBE

if TYPE_CHECKING:
    from common.core.events import DomainEvent
    from common.core.plugin.context import PluginContext

#: 代理从原处理器转发的名称属性（诊断、身份与 ``functools`` 式内省保持原处理器信息）
_FORWARDED_ATTRS = ("__module__", "__name__", "__qualname__", "__doc__")


class EventHandlerFailed(RuntimeError):
    """事件处理器在插件沙箱内失败（异常 / 超时 / 并发拒绝 / 熔断）；计为该订阅方失败。"""


def handler_label(handler: Callable[..., Any]) -> str:
    """处理器的可限定名称（``qualname`` → ``name`` → ``repr``），用于拼出稳定身份。"""

    return str(getattr(handler, "__qualname__", None) or getattr(handler, "__name__", None) or repr(handler))


def sandboxed_handler_identity(package_id: str, handler: Callable[..., Any]) -> str:
    """沙箱代理的稳定身份 ``<包 id>:<qualname>[@<代码首行号>]``（跨进程一致）.

    同一函数内的多个 lambda 限定名相同，用代码首行号区分，身份不依赖登记顺序；
    无代码对象的调用对象（如 ``functools.partial``）省略行号。
    """

    label = handler_label(handler)
    line = getattr(getattr(handler, "__code__", None), "co_firstlineno", None)
    return f"{package_id}:{label}@{line}" if isinstance(line, int) else f"{package_id}:{label}"


def sandboxed_event_handler(context: PluginContext, event_name: str, handler: Callable[..., Any]) -> Callable[..., Any]:
    """把插件处理器包装为经 ``context.execute`` 执行的代理（key 带事件名，身份跨进程稳定）."""

    key = f"{context.package_id}:event:{event_name}"

    def proxy(event: DomainEvent) -> Any:
        result = context.execute(handler, event, key=key)
        if not result.ok:
            raise EventHandlerFailed(result.error)
        return result.value

    for attr in _FORWARDED_ATTRS:
        value = getattr(handler, attr, None)
        if value is not None:
            setattr(proxy, attr, value)
    proxy.__dict__.update(getattr(handler, "__dict__", None) or {})
    setattr(proxy, HANDLER_TARGET_ATTR, handler)
    setattr(proxy, HANDLER_ID_ATTR, sandboxed_handler_identity(context.package_id, handler))
    return proxy


def subscription_handler(context: PluginContext, event_name: str, handler: Callable[..., Any]) -> Callable[..., Any]:
    """登记进事件内核的处理器：进程内处理器套沙箱代理；子进程 worker 代理只补稳定身份.

    子进程模式的事件处理器是持久 worker 代理——已在独立进程内执行、受 RPC 超时约束，
    且 worker 的「禁止重入调用」保护依赖同一宿主线程重入调用锁，套沙箱代理会让调用换到
    沙箱线程而被 worker 锁阻塞到超时，因此原样登记。
    """

    if context.sandbox_policy.mode == "subprocess":
        setattr(handler, HANDLER_ID_ATTR, f"{context.package_id}:{handler_label(handler)}")
        return handler
    return sandboxed_event_handler(context, event_name, handler)


class EventSubscriptionMixin:
    """为插件上下文提供 ``on_event``：事件订阅经沙箱代理登记，清理时自动撤销。"""

    package_id: str

    if TYPE_CHECKING:

        def _permission(self, permission: str) -> AbstractContextManager[None]: ...

        def _record_undo(self, undo: Callable[[], Any]) -> None: ...

        def _count(self, kind: str) -> None: ...

    def on_event(self, event_name: str, handler: Callable[..., Any], *, priority: int = 0) -> Callable[..., Any]:
        """订阅领域事件（权限 ``event.subscribe``）；返回登记进事件内核的处理器.

        进程内处理器经 ``execute`` 在插件沙箱与插件权限作用域内同步执行（key 带事件名）：
        超时 / 并发拒绝 / 熔断 / 异常计为该订阅方失败，不穿透发布方；清理时自动撤销。
        """
        proxy = subscription_handler(cast("PluginContext", self), event_name, handler)
        with self._permission(EVENT_SUBSCRIBE):
            registered = register_event_handler(event_name, proxy, priority=priority)
        self._record_undo(lambda: unregister_event_handler(event_name, registered))
        self._count("events")
        return registered


__all__ = [
    "EventHandlerFailed",
    "EventSubscriptionMixin",
    "sandboxed_event_handler",
    "sandboxed_handler_identity",
    "subscription_handler",
]
