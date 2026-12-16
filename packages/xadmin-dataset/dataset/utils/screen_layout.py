#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏画布窗格（``Screen.layout`` / ``Screen.free_layout``）的规范化与校验。

大屏有三种形态，判定顺序见 ``active_screen_panes``（唯一实现）：

- 自由画布：``layout_mode="free"`` 且自由载荷窗格非空；
- 栅格画布：``layout`` 非空（``layout_mode="grid"``，12 列栅格，行高由前端定义）；
- 轮播：两者皆空（存量形态，零影响）。

本模块是窗格载荷的**单一事实源**：序列化器直接调用两个 ``normalize_*``，
归一化（丢弃未声明键、统一类型）与校验（越界 / 未知仪表盘 / 数量上限）一起做，
避免「写入端能存、读取端解析不了」的脏数据落库。

常量词表与几何小工具在 :mod:`dataset.utils.screen_layout_constants`，窗格公共体
（``pk`` / 类型专属字段 / 动画 / 旋转）在 :mod:`dataset.utils.screen_layout_pane`；
本模块保留两版坐标校验（栅格 / 自由画布）、模板与剪贴板入口、形态判定，并按既有
公开面再导出上述两模块的名字（``from dataset.utils.screen_layout import SCREEN_*``
等调用路径不变）。

坐标系：

- 栅格：``x``/``y`` 为列/行下标（0 起，``x + w <= 12``、``y + h <= 60``），重叠一律拒绝；
- 自由：像素坐标与尺寸，以 ``design_w x design_h`` 为界，**允许重叠**（层级 = 数组顺序）。

两版只差坐标段与重叠判定：``pk`` / ``type`` / ``title`` 与类型专属字段全部经
``_normalize_pane_body`` 归一化，杜绝「同一字段在两套模式两套规则」。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from dataset.utils.screen_layout_constants import (  # noqa: F401  再导出：保持既有调用面
    SCREEN_ANIMATION_DELAY_DEFAULT,
    SCREEN_ANIMATION_DURATION_DEFAULT,
    SCREEN_ANIMATIONS,
    SCREEN_FREE_DEFAULT_H,
    SCREEN_FREE_DEFAULT_W,
    SCREEN_FREE_MAX_DESIGN_H,
    SCREEN_FREE_MAX_DESIGN_W,
    SCREEN_FREE_MAX_PANES,
    SCREEN_FREE_MIN_DESIGN_H,
    SCREEN_FREE_MIN_DESIGN_W,
    SCREEN_FREE_MIN_PANE_SIZE,
    SCREEN_GRID_COLS,
    SCREEN_IMAGE_FITS,
    SCREEN_LAYOUT_MODE_FREE,
    SCREEN_MAX_ANIMATION_MS,
    SCREEN_MAX_FONT_SIZE,
    SCREEN_MAX_GROUP,
    SCREEN_MAX_IMAGE_URL,
    SCREEN_MAX_PANE_ID,
    SCREEN_MAX_PANES,
    SCREEN_MAX_ROTATE,
    SCREEN_MAX_ROWS,
    SCREEN_MAX_TEXT,
    SCREEN_MAX_TITLE,
    SCREEN_METRIC_TYPES,
    SCREEN_MIN_ANIMATION_MS,
    SCREEN_MIN_FONT_SIZE,
    SCREEN_MIN_ROTATE,
    SCREEN_PANE_TYPES,
    SCREEN_TEMPLATE_VERSION_KEEP,
    SCREEN_TEXT_FORMATS,
    ScreenLayoutError,
    _as_int,
    boxes_overlap,
)
from dataset.utils.screen_layout_pane import (  # noqa: F401  再导出：保持既有调用面
    _normalize_basic_pane_fields,
    _normalize_media_pane_fields,
    _normalize_pane_animation,
    _normalize_pane_body,
    _pane_url_allowed,
)

#: 显式导出面：常量 / 几何小工具与窗格体实现已拆到 screen_layout_constants /
#: screen_layout_pane，本模块按既有调用面再导出（mypy no_implicit_reexport 也据此认定导出）。
__all__ = [
    "SCREEN_ANIMATIONS",
    "SCREEN_ANIMATION_DELAY_DEFAULT",
    "SCREEN_ANIMATION_DURATION_DEFAULT",
    "SCREEN_FREE_DEFAULT_H",
    "SCREEN_FREE_DEFAULT_W",
    "SCREEN_FREE_MAX_DESIGN_H",
    "SCREEN_FREE_MAX_DESIGN_W",
    "SCREEN_FREE_MAX_PANES",
    "SCREEN_FREE_MIN_DESIGN_H",
    "SCREEN_FREE_MIN_DESIGN_W",
    "SCREEN_FREE_MIN_PANE_SIZE",
    "SCREEN_GRID_COLS",
    "SCREEN_IMAGE_FITS",
    "SCREEN_LAYOUT_MODE_FREE",
    "SCREEN_MAX_ANIMATION_MS",
    "SCREEN_MAX_FONT_SIZE",
    "SCREEN_MAX_GROUP",
    "SCREEN_MAX_IMAGE_URL",
    "SCREEN_MAX_PANE_ID",
    "SCREEN_MAX_PANES",
    "SCREEN_MAX_ROTATE",
    "SCREEN_MAX_ROWS",
    "SCREEN_MAX_TEXT",
    "SCREEN_MAX_TITLE",
    "SCREEN_METRIC_TYPES",
    "SCREEN_MIN_ANIMATION_MS",
    "SCREEN_MIN_FONT_SIZE",
    "SCREEN_MIN_ROTATE",
    "SCREEN_PANE_TYPES",
    "SCREEN_TEMPLATE_VERSION_KEEP",
    "SCREEN_TEXT_FORMATS",
    "ScreenLayoutError",
    "_as_int",
    "_normalize_basic_pane_fields",
    "_normalize_media_pane_fields",
    "_normalize_pane_animation",
    "_normalize_pane_body",
    "_pane_url_allowed",
    "active_screen_panes",
    "boxes_overlap",
    "normalize_screen_clipboard",
    "normalize_screen_free_layout",
    "normalize_screen_layout",
    "normalize_screen_template",
]


def normalize_screen_layout(raw: Any, dashboard_pks: Any, dataset_pks: Any = ()) -> list[Any]:
    """归一化并校验栅格窗格列表；非法即抛 ``ScreenLayoutError``（消息可读）。

    ``dataset_pks``：指标卡窗格引用的数据集白名单（pk 字符串集合/序列），
    不传则跳过存在性校验（兼容仅做结构校验的调用方，如单测）。
    """
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ScreenLayoutError(_("Invalid screen layout"))
    # 数量上限先于逐窗格校验/重叠判定：后者是 O(n²)（每个窗格与已放置集合逐一比对），
    # 先跑一遍再报「数量超限」会让一条数万窗格的请求在拒绝前吃掉成倍的 CPU
    if len(raw) > SCREEN_MAX_PANES:
        raise ScreenLayoutError(_("Too many screen panes (max {})").format(SCREEN_MAX_PANES))

    known_dashboards = {str(pk) for pk in dashboard_pks}
    known_datasets = {str(pk) for pk in (dataset_pks or ())}
    normalised: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ScreenLayoutError(_("Invalid screen layout pane: {}").format(index + 1))

        pane = _normalize_pane_body(item, index, known_dashboards, known_datasets)
        pane_id = pane["pk"]
        if any(placed["pk"] == pane_id for placed in normalised):
            raise ScreenLayoutError(_("Duplicate screen pane id: {}").format(pane_id))
        x = _as_int(item.get("x"), "x")
        y = _as_int(item.get("y"), "y")
        w = _as_int(item.get("w"), "w")
        h = _as_int(item.get("h"), "h")
        if x < 0 or y < 0:
            raise ScreenLayoutError(_("Screen pane position cannot be negative: {}").format(pane_id))
        if w < 1 or h < 1:
            raise ScreenLayoutError(_("Screen pane size must be positive: {}").format(pane_id))
        if x + w > SCREEN_GRID_COLS:
            raise ScreenLayoutError(_("Screen pane exceeds the grid width: {}").format(pane_id))
        if y + h > SCREEN_MAX_ROWS:
            raise ScreenLayoutError(_("Screen pane exceeds the grid height: {}").format(pane_id))
        pane.update({"x": x, "y": y, "w": w, "h": h})

        for placed in normalised:
            if boxes_overlap(placed, pane):
                raise ScreenLayoutError(_("Screen panes overlap: {}").format(pane_id))
        normalised.append(pane)

    return normalised


def _as_design_size(value: Any, field: str, default: int, minimum: int, maximum: int) -> int:
    """设计画幅单边：缺省取默认值；非整数（bool 显式拒绝）或越界即拒绝。"""
    if value in (None, ""):
        return default
    size = _as_int(value, field)
    if not minimum <= size <= maximum:
        raise ScreenLayoutError(_("Screen design canvas {} must be {}~{}").format(field, minimum, maximum))
    return size


def normalize_screen_free_layout(raw: Any, dashboard_pks: Any, dataset_pks: Any = ()) -> dict[str, Any]:
    """归一化并校验自由画布载荷 ``{design_w, design_h, panes}``；非法即抛 ``ScreenLayoutError``。

    与栅格版的差异只在坐标段与重叠判定：像素坐标（非负）、尺寸下限 16px、不超设计画幅，
    且**不做重叠判定**（层级 = 数组顺序）。空载荷（``None`` / ``""`` / ``{}``）归一化为
    ``{}``（= 未启用自由画布）；``panes`` 为空列表时保留画幅（切回自由模式仍记得设计尺寸）。
    """
    if raw in (None, "", {}):
        return {}
    if not isinstance(raw, dict):
        raise ScreenLayoutError(_("Invalid screen free layout"))

    design_w = _as_design_size(
        raw.get("design_w"), "design_w", SCREEN_FREE_DEFAULT_W, SCREEN_FREE_MIN_DESIGN_W, SCREEN_FREE_MAX_DESIGN_W
    )
    design_h = _as_design_size(
        raw.get("design_h"), "design_h", SCREEN_FREE_DEFAULT_H, SCREEN_FREE_MIN_DESIGN_H, SCREEN_FREE_MAX_DESIGN_H
    )

    panes_raw = raw.get("panes")
    if panes_raw in (None, ""):
        panes_raw = []
    if not isinstance(panes_raw, list):
        raise ScreenLayoutError(_("Invalid screen free layout panes"))
    # 与栅格版同口径：数量上限先判，避免逐窗格归一化在超限载荷上白跑
    if len(panes_raw) > SCREEN_FREE_MAX_PANES:
        raise ScreenLayoutError(_("Too many screen panes (max {})").format(SCREEN_FREE_MAX_PANES))

    known_dashboards = {str(pk) for pk in dashboard_pks}
    known_datasets = {str(pk) for pk in (dataset_pks or ())}
    normalised: list[dict[str, Any]] = []
    for index, item in enumerate(panes_raw):
        if not isinstance(item, dict):
            raise ScreenLayoutError(_("Invalid screen layout pane: {}").format(index + 1))

        pane = _normalize_pane_body(item, index, known_dashboards, known_datasets)
        pane_id = pane["pk"]
        if any(placed["pk"] == pane_id for placed in normalised):
            raise ScreenLayoutError(_("Duplicate screen pane id: {}").format(pane_id))
        x = _as_int(item.get("x"), "x")
        y = _as_int(item.get("y"), "y")
        w = _as_int(item.get("w"), "w")
        h = _as_int(item.get("h"), "h")
        if x < 0 or y < 0:
            raise ScreenLayoutError(_("Screen pane position cannot be negative: {}").format(pane_id))
        if w < SCREEN_FREE_MIN_PANE_SIZE or h < SCREEN_FREE_MIN_PANE_SIZE:
            raise ScreenLayoutError(
                _("Screen pane size must be at least {}px: {}").format(SCREEN_FREE_MIN_PANE_SIZE, pane_id)
            )
        if x + w > design_w:
            raise ScreenLayoutError(_("Screen pane exceeds the canvas width: {}").format(pane_id))
        if y + h > design_h:
            raise ScreenLayoutError(_("Screen pane exceeds the canvas height: {}").format(pane_id))
        pane.update({"x": x, "y": y, "w": w, "h": h})
        normalised.append(pane)

    return {"design_w": design_w, "design_h": design_h, "panes": normalised}


def normalize_screen_clipboard(raw: Any, dashboard_pks: Any, dataset_pks: Any = ()) -> dict[str, Any]:
    """归一化云端剪贴板载荷（``{design_w, design_h, panes}``，与自由画布同形）。

    与模板的差异：**允许没有窗格**（空载荷 = 剪贴板被清空），因此不做「至少一个窗格」
    的检查，只走同一份白名单与坐标校验。
    """
    layout = normalize_screen_free_layout(raw, dashboard_pks, dataset_pks)
    return layout


def normalize_screen_template(raw: Any, dashboard_pks: Any, dataset_pks: Any = ()) -> dict[str, Any]:
    """归一化大屏模板载荷（``{design_w, design_h, panes}``，与自由画布同形）。

    模板就是「自由画布布局的可复用切片」：同一份窗格白名单、同一套画幅与坐标校验，
    故直接复用 free 归一化，只在 API 层留一个语义明确的名字——调用方（模板序列化器）
    不必引用 free 的命名，日后模板若长出独立字段也不影响两侧。
    空模板（无窗格）没有复用价值，直接拒绝。
    """
    layout = normalize_screen_free_layout(raw, dashboard_pks, dataset_pks)
    if not layout.get("panes"):
        raise ScreenLayoutError(_("Screen template needs at least one pane"))
    return layout


def active_screen_panes(screen: Any) -> list[Any]:
    """当前生效的画布窗格（服务端侧「投屏形态判定」的唯一实现）。

    自由模式且自由载荷窗格非空 → 自由窗格；否则栅格载荷非空 → 栅格窗格；皆空 → ``[]``
    （轮播）。服务端数据推送（``dataset.screen_data``）按此展开卡片；展示端按同一顺序
    判定渲染形态，避免两处漂移导致「推了帧但没人渲染」。
    """
    free = getattr(screen, "free_layout", None)
    if getattr(screen, "layout_mode", "") == SCREEN_LAYOUT_MODE_FREE and isinstance(free, dict):
        panes = free.get("panes")
        if isinstance(panes, list) and panes:
            return panes
    layout = getattr(screen, "layout", None)
    return list(layout) if isinstance(layout, list) else []
