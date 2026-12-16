#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏序列化器（自 analysis.py 拆分，行为不变）。

大屏 / 模板 / 模板历史版本 / 云端剪贴板 / 远程控制指令。定义类资源，豁免字段
权限裁剪；窗格引用（仪表盘 / 数据集）按提交者可见域取交集（fail-closed）。

本模块只是**门面**（文件行数门禁）：主体序列化器与窗格引用校验在
:mod:`dataset.serializers.screen_detail`，模板 / 版本 / 剪贴板 / 指令在
:mod:`dataset.serializers.screen_template`。既有导入路径
``from dataset.serializers.screen import ScreenSerializer`` 等保持不变。
"""

from dataset.serializers.screen_detail import (  # noqa: F401  再导出：保持既有调用面
    ScreenListSerializer,
    ScreenSerializer,
    check_metric_value_fields,
    layout_references,
    request_user,
    visible_dashboard_pks,
)
from dataset.serializers.screen_template import (  # noqa: F401  再导出：保持既有调用面
    ScreenClipboardSerializer,
    ScreenCommandSerializer,
    ScreenTemplateSerializer,
    ScreenTemplateVersionSerializer,
    ScreenVersionSerializer,
)

__all__ = [
    "ScreenClipboardSerializer",
    "ScreenCommandSerializer",
    "ScreenListSerializer",
    "ScreenSerializer",
    "ScreenTemplateSerializer",
    "ScreenTemplateVersionSerializer",
    "ScreenVersionSerializer",
    "check_metric_value_fields",
    "layout_references",
    "request_user",
    "visible_dashboard_pks",
]
