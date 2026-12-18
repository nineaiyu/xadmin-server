#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件内核（进程内发布 / 订阅）。

用于跨包异步解耦：同步跨包调用走 Contract / Capability，事件广播走本模块。
事件名统一 ``<package>.<event>`` 小写点分命名（可细分多段，如
``approval.instance.finished``），并携带 schema 版本（``version``，数字点分串）；
订阅方经 ``register_event_handler`` 登记回调（``priority`` 越大越先执行，
同优先级按登记顺序），发布方经 ``emit_event`` 广播。

故障隔离：单个订阅方抛异常只记录日志并继续分发其余订阅方，不影响发布方主流程；
``emit_event`` 返回成功投递的订阅方数量。读写均加锁，分发使用快照（回调内
增删订阅不影响本次分发）。
"""

import itertools
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from common.utils import get_logger

logger = get_logger(__name__)

#: 事件名：``<package>.<event>`` 小写点分，至少两段
_EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
#: 事件 schema 版本：数字点分串
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")

EventHandler = Callable[["DomainEvent"], Any]
EventOutboxSink = Callable[["DomainEvent"], Any]


@dataclass(frozen=True)
class DomainEvent:
    """一次领域事件投递（订阅方回调的唯一入参）。"""

    name: str
    payload: Any = None
    version: str = "1"
    source: str = ""
    #: 事件唯一标识；``compare=False`` 保持既有相等断言兼容
    event_id: str = field(default="", compare=False)
    #: 事件发生时间（UTC ISO-8601 字符串）；``compare=False`` 同上
    occurred_at: str = field(default="", compare=False)


@dataclass(frozen=True)
class EventDispatchReport:
    """本地订阅分发结果（结构化，供发布方与出箱分派器消费）。"""

    delivered: int = 0
    failed: int = 0
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class EventHandlerRegistration:
    """订阅登记快照（诊断 / 枚举用）。"""

    name: str
    handler: EventHandler
    priority: int = 0


_LOCK = threading.RLock()
#: 事件名 → [(priority, 登记序号, handler)]
_HANDLERS: dict[str, list[tuple[int, int, EventHandler]]] = {}
#: 出箱 sink 列表（按登记顺序调用，故障互不影响）
_OUTBOXES: list[EventOutboxSink] = []
_COUNTER = itertools.count()


def _validate_event_name(name: Any) -> str:
    if not isinstance(name, str) or not _EVENT_NAME_RE.match(name):
        raise ValueError(f"event name {name!r} is invalid（需为小写点分命名，如 '<package>.<event>'）")
    return name


def _validate_version(version: Any) -> str:
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise ValueError(f"event version {version!r} is invalid（需为数字点分串，如 '1' / '1.2'）")
    return version


def register_event_handler(
    name: str,
    handler: EventHandler,
    *,
    priority: int = 0,
) -> EventHandler:
    """登记事件订阅方，返回 ``handler``；重复登记同一订阅方 fail-fast。"""
    _validate_event_name(name)
    if not callable(handler):
        raise TypeError(f"event handler must be callable, got {type(handler).__name__}")
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise TypeError(f"event handler priority must be int, got {priority!r}")
    with _LOCK:
        entries = _HANDLERS.setdefault(name, [])
        for _priority, _sequence, existing in entries:
            if existing is handler or existing == handler:
                raise ValueError(f"event handler for {name!r} already registered（重复登记）")
        entries.append((priority, next(_COUNTER), handler))
    return handler


def unregister_event_handler(name: str, handler: EventHandler) -> bool:
    """撤销事件订阅（幂等：未登记返回 ``False``）。"""
    _validate_event_name(name)
    with _LOCK:
        entries = _HANDLERS.get(name)
        if not entries:
            return False
        for index, (_priority, _sequence, existing) in enumerate(entries):
            if existing is handler or existing == handler:
                entries.pop(index)
                if not entries:
                    _HANDLERS.pop(name, None)
                return True
    return False


def list_event_handlers(name: str | None = None) -> tuple[EventHandlerRegistration, ...]:
    """订阅列表快照（按分发顺序：优先级降序、同优先级按登记先后）。

    ``name`` 为空时返回全部事件（先按事件名排序、再按分发顺序展开）。
    """
    with _LOCK:
        names = [name] if name is not None else sorted(_HANDLERS)
        registrations: list[EventHandlerRegistration] = []
        for event_name in names:
            entries = sorted(_HANDLERS.get(event_name, []), key=lambda item: (-item[0], item[1]))
            registrations.extend(
                EventHandlerRegistration(name=event_name, handler=handler, priority=priority)
                for priority, _sequence, handler in entries
            )
        return tuple(registrations)


def register_event_outbox(sink: EventOutboxSink) -> EventOutboxSink:
    """登记事件出箱 sink，返回 ``sink``；重复登记同一 sink fail-fast。"""
    if not callable(sink):
        raise TypeError(f"event outbox sink must be callable, got {type(sink).__name__}")
    with _LOCK:
        for existing in _OUTBOXES:
            if existing is sink or existing == sink:
                raise ValueError("event outbox sink already registered（重复登记）")
        _OUTBOXES.append(sink)
    return sink


def unregister_event_outbox(sink: EventOutboxSink) -> bool:
    """撤销事件出箱 sink（幂等：未登记返回 ``False``）。"""
    with _LOCK:
        for index, existing in enumerate(_OUTBOXES):
            if existing is sink or existing == sink:
                _OUTBOXES.pop(index)
                return True
    return False


def list_event_outboxes() -> tuple[EventOutboxSink, ...]:
    """事件出箱 sink 列表快照（按登记顺序）。"""
    with _LOCK:
        return tuple(_OUTBOXES)


def reset_event_outboxes() -> None:
    """清空事件出箱 sink（测试隔离用）。"""
    with _LOCK:
        _OUTBOXES.clear()


def _dispatch_to_outboxes(event: DomainEvent) -> None:
    with _LOCK:
        sinks = list(_OUTBOXES)
    for sink in sinks:
        try:
            sink(event)
        except Exception:  # noqa: BLE001 出箱 sink 失败不得影响本地订阅与发布方
            logger.exception("domain event outbox sink failed: event=%s sink=%r", event.name, sink)


def dispatch_event(event: DomainEvent) -> EventDispatchReport:
    """仅投递本地订阅方（不触发出箱 sink），返回结构化投递报告。

    单个订阅方异常只记录日志并计入 ``failed``，不阻断其余订阅方。
    """
    _validate_event_name(event.name)
    _validate_version(event.version)
    with _LOCK:
        entries = sorted(_HANDLERS.get(event.name, []), key=lambda item: (-item[0], item[1]))
    delivered = 0
    failed = 0
    errors: list[str] = []
    for _priority, _sequence, handler in entries:
        try:
            handler(event)
        except Exception as exc:  # noqa: BLE001 单个订阅方失败不得影响其他订阅方与发布方
            logger.exception("domain event handler failed: event=%s handler=%r", event.name, handler)
            failed += 1
            errors.append(f"{type(exc).__name__}: {exc}")
            continue
        delivered += 1
    return EventDispatchReport(delivered=delivered, failed=failed, errors=tuple(errors))


def emit_event(
    name: str,
    payload: Any = None,
    *,
    version: str = "1",
    source: str = "",
    event_id: str | None = None,
) -> int:
    """广播领域事件；返回本地成功投递的订阅方数量（无订阅返回 0）。

    先调用全部出箱 sink（跨进程投递前提，故障隔离；sink 处于事务块内时可按
    ``transaction.on_commit`` 延迟入箱），再分发给本地订阅方；
    单个订阅方 / sink 异常只记日志，不阻断其余订阅方与发布方主流程。
    """
    _validate_event_name(name)
    _validate_version(version)
    event = DomainEvent(
        name=name,
        payload=payload,
        version=version,
        source=source,
        event_id=event_id or uuid4().hex,
        occurred_at=datetime.now(UTC).isoformat(),
    )
    _dispatch_to_outboxes(event)
    return dispatch_event(event).delivered


def reset_event_handlers(name: str | None = None) -> None:
    """清空事件订阅（指定 ``name`` 只清该事件；否则清空全部；测试隔离用）。"""
    with _LOCK:
        if name is None:
            _HANDLERS.clear()
        else:
            _HANDLERS.pop(name, None)
