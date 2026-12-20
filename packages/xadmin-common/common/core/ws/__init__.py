#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内核 WebSocket 通用能力（纯内核，不依赖业务 app，供业务包与插件 SDK 共用）。"""

from __future__ import annotations

from typing import Any

from common.core.ws.base import AsyncJsonWebsocket as AsyncJsonWebsocket
from common.core.ws.protocol import PROTOCOL_VERSION as PROTOCOL_VERSION
from common.core.ws.protocol import CoreAction as CoreAction

__all__ = ["AsyncJsonWebsocket", "CoreAction", "PROTOCOL_VERSION"]


def __getattr__(name: str) -> Any:
    """在线态 / 会话推送原语（惰性解析，避免包导入期即读取 channel layer）。"""
    from common.core.ws import presence

    if name in presence.__all__:
        return getattr(presence, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
