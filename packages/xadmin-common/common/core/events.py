#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件内核（进程内发布 / 订阅）。

用于跨包异步解耦：同步跨包调用走 Contract / Capability，事件广播走本模块。
事件名统一 ``<package>.<event>`` 小写点分命名（可细分多段，如
``approval.instance.finished``），并携带 schema 版本（``version``，数字点分串）；
订阅方经 ``register_event_handler`` 登记回调（``priority`` 越大越先执行，
同优先级按登记顺序），发布方经 ``emit_event`` 广播。

故障隔离：单个订阅方抛出任何异常（含 ``SystemExit`` 等 ``BaseException``）只记录日志
并继续分发其余订阅方，不影响发布方主流程；``emit_event`` 返回成功投递的订阅方数量。
读写均加锁，分发使用快照（回调内增删订阅不影响本次分发）。

发布顺序与出箱：``emit_event`` **先同步分发本地订阅方，再把事件与分发报告交给出箱
sink**（跨进程投递）。每个订阅方有稳定身份（:func:`handler_identity`），分发报告带上
「已成功执行的订阅方身份」；出箱分派器把身份记在行上并经 ``skip`` 跳过已处理过的
订阅方——同一事件对每个订阅方恰好处理一次，失败则是至少一次。耐久性取舍：进程在
两步之间崩溃时本地订阅方已处理、跨进程副本可能丢失。
"""

import inspect
import itertools
import re
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from common.utils import get_logger

logger = get_logger(__name__)

#: 事件名：``<package>.<event>`` 小写点分，至少两段
_EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
#: 事件 schema 版本：数字点分串
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")

EventHandler = Callable[..., Any]
#: 出箱 sink：``sink(event)`` 或 ``sink(event, report)``（第二个位置参数接收本地分发报告）
EventOutboxSink = Callable[..., Any]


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
    #: 已成功执行的订阅方身份（按分发顺序；出箱据此跳过已处理过的订阅方）
    delivered_handlers: tuple[str, ...] = ()


@dataclass(frozen=True)
class EventHandlerRegistration:
    """订阅登记快照（诊断 / 枚举用）。"""

    name: str
    handler: EventHandler
    priority: int = 0


#: 订阅方稳定身份属性（``PluginContext.on_event`` 登记的沙箱代理写入；缺省按 ``module.qualname`` 推导）
HANDLER_ID_ATTR = "xadmin_handler_id"
#: 沙箱代理所包装的原处理器属性（登记去重与撤销时代理与原函数视为同一订阅方）
HANDLER_TARGET_ATTR = "xadmin_handler_target"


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


def handler_identity(handler: EventHandler) -> str:
    """返回订阅方稳定身份：显式 ``xadmin_handler_id`` 优先，否则 ``module.qualname``.

    经 ``PluginContext.on_event`` 登记的沙箱代理带 ``<包 id>:<qualname>``；同一事件内身份重复时
    由 :func:`_ordered_identities` 按分发顺序追加 ``#序号``。无可限定名称的调用对象（如
    ``functools.partial``）退回 ``repr``，只在进程内稳定。
    """

    explicit = getattr(handler, HANDLER_ID_ATTR, None)
    if isinstance(explicit, str) and explicit:
        return explicit
    module = getattr(handler, "__module__", None)
    qualname = getattr(handler, "__qualname__", None) or getattr(handler, "__name__", None) or repr(handler)
    return f"{module}.{qualname}" if module else str(qualname)


def _sorted_entries(name: str) -> list[tuple[int, int, EventHandler]]:
    return sorted(_HANDLERS.get(name, []), key=lambda item: (-item[0], item[1]))


def _ordered_identities(entries: list[tuple[int, int, EventHandler]]) -> tuple[str, ...]:
    """按分发顺序给订阅方分配身份（重复身份追加 ``#序号``，保证同一事件内身份唯一）。"""

    seen: dict[str, int] = {}
    identities: list[str] = []
    for _priority, _sequence, handler in entries:
        base = handler_identity(handler)
        count = seen.get(base, 0)
        seen[base] = count + 1
        identities.append(base if count == 0 else f"{base}#{count}")
    return tuple(identities)


def event_handler_identities(name: str) -> tuple[str, ...]:
    """某事件全部本地订阅方的身份（按分发顺序，规则与 :func:`dispatch_event` 的报告一致）。"""

    with _LOCK:
        return _ordered_identities(_sorted_entries(name))


def _handler_target(handler: EventHandler) -> EventHandler:
    """订阅方对应的原处理器（非沙箱代理时就是自身）。"""

    return cast(EventHandler, getattr(handler, HANDLER_TARGET_ATTR, handler))


def _same_subscriber(existing: EventHandler, handler: EventHandler) -> bool:
    """是否同一订阅方：对象相等，或沙箱代理与原处理器（含同一原处理器的两个代理）."""

    return existing is handler or existing == handler or _handler_target(existing) is _handler_target(handler)


def register_event_handler(
    name: str,
    handler: EventHandler,
    *,
    priority: int = 0,
) -> EventHandler:
    """登记事件订阅方，返回 ``handler``；重复登记同一订阅方 fail-fast."""
    _validate_event_name(name)
    if not callable(handler):
        raise TypeError(f"event handler must be callable, got {type(handler).__name__}")
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise TypeError(f"event handler priority must be int, got {priority!r}")
    with _LOCK:
        entries = _HANDLERS.setdefault(name, [])
        for _priority, _sequence, existing in entries:
            if _same_subscriber(existing, handler):
                raise ValueError(f"event handler for {name!r} already registered（重复登记）")
        entries.append((priority, next(_COUNTER), handler))
    return handler


def unregister_event_handler(name: str, handler: EventHandler) -> bool:
    """撤销事件订阅（幂等：未登记返回 ``False``；以沙箱代理或其原处理器撤销均可命中）。"""
    _validate_event_name(name)
    with _LOCK:
        entries = _HANDLERS.get(name)
        if not entries:
            return False
        for index, (_priority, _sequence, existing) in enumerate(entries):
            if _same_subscriber(existing, handler):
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
            registrations.extend(
                EventHandlerRegistration(name=event_name, handler=handler, priority=priority)
                for priority, _sequence, handler in _sorted_entries(event_name)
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


def _sink_accepts_report(sink: EventOutboxSink) -> bool:
    """出箱 sink 是否接收第二个位置参数（本地分发报告）；签名不可内省时按单参处理。"""

    try:
        parameters = list(inspect.signature(sink).parameters.values())
    except (TypeError, ValueError):
        return False
    if any(parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters):
        return True
    positional = [
        parameter
        for parameter in parameters
        if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 2


def _dispatch_to_outboxes(event: DomainEvent, report: EventDispatchReport) -> None:
    with _LOCK:
        sinks = list(_OUTBOXES)
    for sink in sinks:
        try:
            if _sink_accepts_report(sink):
                sink(event, report)
            else:
                sink(event)
        except Exception:  # noqa: BLE001 出箱 sink 失败不得影响本地订阅与发布方
            logger.exception("domain event outbox sink failed: event=%s sink=%r", event.name, sink)


def dispatch_event(event: DomainEvent, *, skip: Collection[str] = ()) -> EventDispatchReport:
    """仅投递本地订阅方（不触发出箱 sink），返回结构化投递报告。

    ``skip`` 为已处理过的订阅方身份集合（出箱按订阅方去重）：命中的订阅方本次不执行、
    不计数。单个订阅方抛出任何异常（含 ``SystemExit`` 等 ``BaseException``）只记录日志
    并计入 ``failed``，不阻断其余订阅方，也不穿透发布方。
    """
    _validate_event_name(event.name)
    _validate_version(event.version)
    with _LOCK:
        entries = _sorted_entries(event.name)
    identities = _ordered_identities(entries)
    skipped = frozenset(skip)
    delivered = 0
    failed = 0
    errors: list[str] = []
    handled: list[str] = []
    for (_priority, _sequence, handler), identity in zip(entries, identities, strict=True):
        if identity in skipped:
            continue
        try:
            handler(event)
        except BaseException as exc:  # noqa: BLE001 单个订阅方失败（含 SystemExit）不得影响其他订阅方与发布方
            logger.exception("domain event handler failed: event=%s handler=%r", event.name, handler)
            failed += 1
            errors.append(f"{type(exc).__name__}: {exc}")
            continue
        delivered += 1
        handled.append(identity)
    return EventDispatchReport(
        delivered=delivered,
        failed=failed,
        errors=tuple(errors),
        delivered_handlers=tuple(handled),
    )


def emit_event(
    name: str,
    payload: Any = None,
    *,
    version: str = "1",
    source: str = "",
    event_id: str | None = None,
) -> int:
    """广播领域事件；返回本地成功投递的订阅方数量（无订阅返回 0）。

    先同步分发给本地订阅方，再把事件与本地分发报告交给全部出箱 sink（跨进程投递；
    sink 可只收 ``event`` 或收 ``(event, report)``，故障隔离；sink 处于事务块内时可按
    ``transaction.on_commit`` 延迟入箱）。单个订阅方 / sink 异常只记日志，不阻断其余
    订阅方与发布方主流程。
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
    report = dispatch_event(event)
    _dispatch_to_outboxes(event, report)
    return report.delivered


def reset_event_handlers(name: str | None = None) -> None:
    """清空事件订阅（指定 ``name`` 只清该事件；否则清空全部；测试隔离用）。"""
    with _LOCK:
        if name is None:
            _HANDLERS.clear()
        else:
            _HANDLERS.pop(name, None)
