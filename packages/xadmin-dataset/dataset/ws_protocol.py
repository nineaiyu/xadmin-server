#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""数据分析域 WebSocket 动作枚举（dataset 包内协议面，不依赖聊天室协议模块）."""

from enum import StrEnum


class DatasetAction(StrEnum):
    """数据集 / 仪表盘 / 大屏推送与上行动作。"""

    SCREEN_COMMAND = "screen_command"  # 大屏远程控制指令（ws/screen 下行单向）
    SCREEN_DATA = "screen_data"  # 大屏服务端聚合数据推送（ws/screen 下行单向）
    SCREEN_PAGE_STATE = "screen_page_state"  # 大屏展示端当前页上报（ws/screen 上行单向）
    DASHBOARD_DATA = "dashboard_data"  # 仪表盘服务端聚合数据推送（ws/dashboard 下行单向）
