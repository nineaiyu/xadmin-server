#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""内核 WebSocket 帧协议常量与内核动作枚举（纯内核，不依赖业务 app）."""

from __future__ import annotations

from enum import StrEnum

PROTOCOL_VERSION = 1


class CoreAction(StrEnum):
    """内核通用动作（心跳 / 用户信息 / 站内信推送 / 任务日志 / 监控面板）。"""

    PING = "ping"  # 心跳：上行 ping → 下行 data='pong'
    USERINFO = "userinfo"  # 请求/推送当前登录用户信息
    PUSH_MESSAGE = "push_message"  # 站内信/通知推送
    TASK_LOG = "task_log"  # 任务执行日志增量推送（task/ws.py）
    MONITOR = "monitor"  # 监控面板指标推送（system/ws_monitor.py）
