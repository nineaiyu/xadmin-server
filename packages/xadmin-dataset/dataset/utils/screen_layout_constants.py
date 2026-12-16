#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏画布窗格的常量词表、错误类型与几何 / 类型小工具。

自 ``screen_layout`` 拆出（文件行数门禁）：这些是窗格归一化
（:mod:`dataset.utils.screen_layout_pane`）与两版坐标校验（栅格 / 自由画布）
共用的公共词表，本身不含任何校验流程。既有导入面
``dataset.utils.screen_layout`` 经门面再导出，调用方无需改动。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

#: 允许的窗格类型：仪表盘 / 文本 / 时钟 / 指标卡 / 图片
SCREEN_PANE_TYPES = ("dashboard", "text", "clock", "metric", "image", "video", "html")
#: 栅格列数（与前端 grid-template-columns 一致）
SCREEN_GRID_COLS = 12
#: 行数上限：够大屏纵向堆叠，同时挡住无意义的天文数字
SCREEN_MAX_ROWS = 60
#: 窗格数量上限（栅格；自由画布元素更碎，见 SCREEN_FREE_MAX_PANES）
SCREEN_MAX_PANES = 24
#: 文本窗格内容长度上限
SCREEN_MAX_TEXT = 2000
#: 窗格标题长度上限
SCREEN_MAX_TITLE = 64
#: 窗格标识长度上限（前端生成，仅用于定位）
SCREEN_MAX_PANE_ID = 64
#: 字号范围：大屏远距离阅读，低于 14 无意义；上限放宽到 200（标语 / 时钟等大幅文字）
SCREEN_MIN_FONT_SIZE = 14
SCREEN_MAX_FONT_SIZE = 200
#: 指标卡窗格的聚合口径（与数据集聚合 ALLOWED_METRICS 同口径）
SCREEN_METRIC_TYPES = ("count", "sum", "avg")
#: 图片窗格的填充方式
SCREEN_IMAGE_FITS = ("cover", "contain", "fill")
#: 图片地址长度上限
SCREEN_MAX_IMAGE_URL = 512

#: 自由画布模式标识（与 ``Screen.LayoutMode.FREE`` 同值；本模块刻意不依赖模型）
SCREEN_LAYOUT_MODE_FREE = "free"
#: 自由画布窗格数量上限（元素更碎，比栅格版放宽）
SCREEN_FREE_MAX_PANES = 60
#: 自由画布窗格最小尺寸（px）：再小已无法呈现内容
SCREEN_FREE_MIN_PANE_SIZE = 16
#: 基准设计画幅缺省值（px）：投屏按设计画幅等比缩放
SCREEN_FREE_DEFAULT_W = 1920
SCREEN_FREE_DEFAULT_H = 1080
#: 基准设计画幅允许范围（px）：挡住无意义的画幅（过小编辑不了 / 过大无消费场景）
SCREEN_FREE_MIN_DESIGN_W = 320
SCREEN_FREE_MAX_DESIGN_W = 7680
SCREEN_FREE_MIN_DESIGN_H = 240
SCREEN_FREE_MAX_DESIGN_H = 4320

#: 窗格旋转角度范围（度）：**视觉旋转**，不参与几何（吸附 / 框选 / 对齐仍按轴对齐盒）
SCREEN_MIN_ROTATE = -180
SCREEN_MAX_ROTATE = 180
#: 入场动画；none 为缺省且不下发（载荷精简 + 旧版兼容）
SCREEN_ANIMATIONS = ("none", "fade", "slide-up", "slide-down", "slide-left", "slide-right", "zoom-in")
#: 动画时长 / 延迟（毫秒）：缺省值不下发（组件基线 = 320ms 无延迟）
SCREEN_ANIMATION_DURATION_DEFAULT = 320
SCREEN_ANIMATION_DELAY_DEFAULT = 0
SCREEN_MIN_ANIMATION_MS = 0
SCREEN_MAX_ANIMATION_MS = 5000
#: 文本窗格格式：plain 缺省（不下发）/ rich（受限标记，前端先转义再套白名单渲染）
SCREEN_TEXT_FORMATS = ("plain", "rich")

#: 模板历史版本保留数：超出裁剪最旧，避免版本表无限增长
SCREEN_TEMPLATE_VERSION_KEEP = 10
#: 模板分组名长度上限
SCREEN_MAX_GROUP = 40


class ScreenLayoutError(ValueError):
    """窗格载荷非法（消息可直接回给调用方）。"""


def boxes_overlap(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """两个窗格是否在栅格上重叠（边界相接不算重叠）。"""
    return not (
        first["x"] + first["w"] <= second["x"]
        or second["x"] + second["w"] <= first["x"]
        or first["y"] + first["h"] <= second["y"]
        or second["y"] + second["h"] <= first["y"]
    )


def _as_int(value: Any, field: str) -> int:
    # bool 是 int 的子类：True 会被静默当成 1，必须显式拒绝
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScreenLayoutError(_("Invalid screen layout box: {}").format(field))
    return value
