# -*- coding: utf-8 -*-
"""出箱测试用模块级事件订阅方：身份为 ``module.qualname``，父 / 子进程登记后身份一致."""

from __future__ import annotations

import os
from pathlib import Path

MARKER_ENV = "XADMIN_OUTBOX_TEST_MARKER"


def _record(event, tag: str) -> None:
    marker = os.environ.get(MARKER_ENV, "")
    if marker:
        with Path(marker).open("a", encoding="utf-8") as handle:
            handle.write(f"{tag}:{event.event_id}:{event.payload!r}\n")


def on_stock_changed(event) -> None:
    """模拟「只在 celery 进程注册的宿主订阅方」."""

    _record(event, "stock")


def on_stock_audit(event) -> None:
    """与 ``on_stock_changed`` 订阅同一事件的另一个订阅方（身份不同）."""

    _record(event, "audit")
