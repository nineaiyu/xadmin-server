#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""领域事件出箱运行参数（环境变量解析；供 :mod:`devtools.services.event_outbox` 使用）.

开关默认生产开启；pytest 下默认关闭（显式环境变量可覆盖），避免既有单测无 DB 标记时
产生数据库写入。数值参数非法 / 非正时回落默认值。
"""

from __future__ import annotations

import os
from typing import Any

#: 出箱总开关（合法真 / 假值优先于 pytest 与 settings 推断）
EVENT_OUTBOX_ENABLED_ENV = "XADMIN_EVENT_OUTBOX_ENABLED"
#: 单事件最大尝试次数（正整数，默认 5）
EVENT_OUTBOX_MAX_ATTEMPTS_ENV = "XADMIN_EVENT_OUTBOX_MAX_ATTEMPTS"
#: 退避基数秒数（正整数，默认 5）
EVENT_OUTBOX_RETRY_BASE_ENV = "XADMIN_EVENT_OUTBOX_RETRY_BASE_SECONDS"
#: processing 租约秒数（超过未完成即回收重试，默认 300）
EVENT_OUTBOX_LEASE_ENV = "XADMIN_EVENT_OUTBOX_LEASE_SECONDS"
#: watcher 自动分派节流间隔秒数（默认 1）
EVENT_OUTBOX_DISPATCH_INTERVAL_ENV = "XADMIN_EVENT_OUTBOX_DISPATCH_INTERVAL_SECONDS"
#: 已投递行跨进程补投的回看窗口秒数（0 关闭；默认 300）
EVENT_OUTBOX_DELIVERED_RESCAN_ENV = "XADMIN_EVENT_OUTBOX_DELIVERED_RESCAN_SECONDS"
#: 已投递行保留天数（超过即清理；默认 7）
EVENT_OUTBOX_RETENTION_DAYS_ENV = "XADMIN_EVENT_OUTBOX_RETENTION_DAYS"
#: 自动分派顺带做保留期清理的最小间隔秒数（默认 3600）
EVENT_OUTBOX_PURGE_INTERVAL_ENV = "XADMIN_EVENT_OUTBOX_PURGE_INTERVAL_SECONDS"

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_RETRY_BASE_SECONDS = 5
DEFAULT_LEASE_SECONDS = 300
DEFAULT_DISPATCH_INTERVAL_SECONDS = 1.0
DEFAULT_DELIVERED_RESCAN_SECONDS = 300.0
DEFAULT_RETENTION_DAYS = 7
DEFAULT_PURGE_INTERVAL_SECONDS = 3600.0

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _parse_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return None


def _settings_enabled() -> bool | None:
    try:
        from django.conf import settings

        if not settings.configured or not hasattr(settings, "XADMIN_EVENT_OUTBOX_ENABLED"):
            return None
        return _parse_bool(settings.XADMIN_EVENT_OUTBOX_ENABLED)
    except Exception:  # noqa: BLE001 Django 未配置按未设置处理
        return None


def event_outbox_enabled() -> bool:
    """是否启用领域事件出箱（环境变量 > pytest 关闭 > settings 同名项 > 默认开启）。"""

    raw = _parse_bool(os.environ.get(EVENT_OUTBOX_ENABLED_ENV))
    if raw is not None:
        return raw
    if os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        return False
    configured = _settings_enabled()
    if configured is not None:
        return configured
    return True


def _env_number(name: str, default: float, *, converter: Any = float) -> float:
    """非负数值参数（0 合法，表示关闭 / 不节流）；非法或负数回落默认值。"""

    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = converter(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def event_outbox_max_attempts() -> int:
    """单事件最大投递尝试次数（非法 / 非正值回落默认 5）。"""

    return _env_positive_int(EVENT_OUTBOX_MAX_ATTEMPTS_ENV, DEFAULT_MAX_ATTEMPTS)


def event_outbox_retry_base_seconds() -> int:
    """重试退避基数秒数（非法 / 非正值回落默认 5）。"""

    return _env_positive_int(EVENT_OUTBOX_RETRY_BASE_ENV, DEFAULT_RETRY_BASE_SECONDS)


def event_outbox_lease_seconds() -> int:
    """processing 租约秒数（非法 / 非正值回落默认 300）。"""

    return _env_positive_int(EVENT_OUTBOX_LEASE_ENV, DEFAULT_LEASE_SECONDS)


def event_outbox_dispatch_interval_seconds() -> float:
    """自动分派节流间隔秒数（非负；非法回落默认 1 秒）。"""

    return _env_number(EVENT_OUTBOX_DISPATCH_INTERVAL_ENV, DEFAULT_DISPATCH_INTERVAL_SECONDS, converter=float)


def event_outbox_delivered_rescan_seconds() -> float:
    """已投递行跨进程补投的回看窗口秒数（非负，0 关闭；非法回落默认 300 秒）。"""

    return _env_number(EVENT_OUTBOX_DELIVERED_RESCAN_ENV, DEFAULT_DELIVERED_RESCAN_SECONDS, converter=float)


def event_outbox_purge_interval_seconds() -> float:
    """自动分派顺带做保留期清理的最小间隔秒数（非负，0 表示每轮都清理；非法回落默认 3600 秒）。"""

    return _env_number(EVENT_OUTBOX_PURGE_INTERVAL_ENV, DEFAULT_PURGE_INTERVAL_SECONDS, converter=float)


def event_outbox_retention_days() -> int:
    """已投递行保留天数（非负整数，0 表示每次清理都删；非法 / 负数回落默认 7 天）。"""

    raw = os.environ.get(EVENT_OUTBOX_RETENTION_DAYS_ENV, "").strip()
    if not raw:
        return DEFAULT_RETENTION_DAYS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RETENTION_DAYS
    return value if value >= 0 else DEFAULT_RETENTION_DAYS
