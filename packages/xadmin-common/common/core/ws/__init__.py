#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内核 WebSocket 通用能力（纯内核，不依赖业务 app，供业务包与插件 SDK 共用）。"""

from __future__ import annotations

from common.core.ws.base import AsyncJsonWebsocket as AsyncJsonWebsocket

__all__ = ["AsyncJsonWebsocket"]
