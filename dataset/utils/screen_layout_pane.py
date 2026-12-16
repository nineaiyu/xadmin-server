#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏画布窗格体（``pk`` / ``type`` / 标题 / 旋转 / 动画 / 类型专属字段）的归一化。

自 ``screen_layout`` 拆出（文件行数门禁）：坐标段（栅格下标 vs 像素）与重叠判定
由两个 ``normalize_*`` 各自处理，窗格公共体只在这里定义一次——两版只差坐标，
类型字段不会分叉。既有导入面 ``dataset.utils.screen_layout`` 经门面再导出，
调用方无需改动。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _

from dataset.utils.screen_layout_constants import (
    SCREEN_ANIMATION_DELAY_DEFAULT,
    SCREEN_ANIMATION_DURATION_DEFAULT,
    SCREEN_ANIMATIONS,
    SCREEN_IMAGE_FITS,
    SCREEN_MAX_ANIMATION_MS,
    SCREEN_MAX_FONT_SIZE,
    SCREEN_MAX_IMAGE_URL,
    SCREEN_MAX_PANE_ID,
    SCREEN_MAX_ROTATE,
    SCREEN_MAX_TEXT,
    SCREEN_MAX_TITLE,
    SCREEN_METRIC_TYPES,
    SCREEN_MIN_ANIMATION_MS,
    SCREEN_MIN_FONT_SIZE,
    SCREEN_MIN_ROTATE,
    SCREEN_PANE_TYPES,
    SCREEN_TEXT_FORMATS,
    ScreenLayoutError,
    _as_int,
)


def _pane_url_allowed(url: str) -> bool:
    """窗格外链地址是否可收：http(s) 绝对地址，或站内根相对路径（`/` 开头）。

    刻意拒绝 `//` 开头的 protocol-relative 地址（等价「可跳任意 host」的注入向量）
    与 `javascript:` / `data:` / `vbscript:` 等其它协议。
    """
    return url.startswith(("https://", "http://")) or (url.startswith("/") and not url.startswith("//"))


def _normalize_pane_animation(item: dict[str, Any], pane: dict[str, Any], pane_id: str) -> None:
    """入场动画段归一化（展示态播放）；none 为缺省不下发，时长/延迟/循环仅配了动画才收。"""
    animation = str(item.get("animation") or "none").strip() or "none"
    if animation not in SCREEN_ANIMATIONS:
        raise ScreenLayoutError(_("Invalid screen pane animation: {}").format(pane_id))
    if animation == "none":
        return
    pane["animation"] = animation
    # 时长 / 延迟 / 循环：只在真的配了动画时才有意义（none 时静默忽略，不落库）
    duration = _as_int(
        item.get("animation_duration", SCREEN_ANIMATION_DURATION_DEFAULT),
        "animation_duration",
    )
    if not SCREEN_MIN_ANIMATION_MS <= duration <= SCREEN_MAX_ANIMATION_MS:
        raise ScreenLayoutError(
            _("Screen pane animation duration must be {}~{}: {}").format(
                SCREEN_MIN_ANIMATION_MS, SCREEN_MAX_ANIMATION_MS, pane_id
            )
        )
    if duration != SCREEN_ANIMATION_DURATION_DEFAULT:
        pane["animation_duration"] = duration
    delay = _as_int(
        item.get("animation_delay", SCREEN_ANIMATION_DELAY_DEFAULT),
        "animation_delay",
    )
    if not SCREEN_MIN_ANIMATION_MS <= delay <= SCREEN_MAX_ANIMATION_MS:
        raise ScreenLayoutError(
            _("Screen pane animation delay must be {}~{}: {}").format(
                SCREEN_MIN_ANIMATION_MS, SCREEN_MAX_ANIMATION_MS, pane_id
            )
        )
    if delay != SCREEN_ANIMATION_DELAY_DEFAULT:
        pane["animation_delay"] = delay
    if item.get("animation_loop"):
        pane["animation_loop"] = True


def _normalize_basic_pane_fields(
    item: dict[str, Any],
    pane: dict[str, Any],
    pane_type: str,
    pane_id: str,
    known_dashboards: set[str],
    known_datasets: set[str],
) -> None:
    """基础类型窗格字段：仪表盘引用 / 文本 / 时钟字号 / 指标卡（按需就地写入 pane）。"""
    if pane_type == "dashboard":
        dashboard_pk = str(item.get("dashboard") or "").strip()
        if not dashboard_pk or dashboard_pk not in known_dashboards:
            raise ScreenLayoutError(_("Unknown dashboard in pane: {}").format(pane_id))
        pane["dashboard"] = dashboard_pk

    if pane_type == "text":
        text = str(item.get("text") or "")
        if len(text) > SCREEN_MAX_TEXT:
            raise ScreenLayoutError(_("Screen pane text is too long: {}").format(pane_id))
        pane["text"] = text
        align = str(item.get("align") or "left")
        if align not in ("left", "center", "right"):
            raise ScreenLayoutError(_("Invalid screen pane align: {}").format(pane_id))
        pane["align"] = align
        # 文本格式：plain 缺省不下发；rich = 受限标记（渲染侧先转义再套白名单）
        text_format = str(item.get("text_format") or "plain").strip() or "plain"
        if text_format not in SCREEN_TEXT_FORMATS:
            raise ScreenLayoutError(_("Invalid screen pane text format: {}").format(pane_id))
        if text_format != "plain":
            pane["text_format"] = text_format

    if pane_type in ("text", "clock"):
        # 字号：14~200px（时钟 / 标语等大幅文字需要更大的字号空间）
        size = item.get("size", 24 if pane_type == "text" else 40)
        size = _as_int(size, "size")
        if not SCREEN_MIN_FONT_SIZE <= size <= SCREEN_MAX_FONT_SIZE:
            raise ScreenLayoutError(
                _("Screen pane font size must be {}~{}: {}").format(SCREEN_MIN_FONT_SIZE, SCREEN_MAX_FONT_SIZE, pane_id)
            )
        pane["size"] = size

    if pane_type == "metric":
        dataset_pk = str(item.get("dataset") or "").strip()
        if not dataset_pk or (known_datasets and dataset_pk not in known_datasets):
            raise ScreenLayoutError(_("Unknown dataset in pane: {}").format(pane_id))
        metric = str(item.get("metric") or "count").strip()
        if metric not in SCREEN_METRIC_TYPES:
            raise ScreenLayoutError(_("Invalid screen pane metric: {}").format(pane_id))
        value_field = str(item.get("value_field") or "").strip()
        if metric in ("sum", "avg") and not value_field:
            raise ScreenLayoutError(_("Value field is required for {} in {}").format(metric, pane_id))
        if len(value_field) > 128:
            raise ScreenLayoutError(_("Invalid screen pane value field: {}").format(pane_id))
        pane["dataset"] = dataset_pk
        pane["metric"] = metric
        if value_field:
            pane["value_field"] = value_field
        # 分组/时间桶透传：由序列化器按可见数据集复核列/枚举
        pane.update({key: value for key in ("group_by", "date_trunc") if (value := str(item.get(key) or "").strip())})


def _normalize_media_pane_fields(item: dict[str, Any], pane: dict[str, Any], pane_type: str, pane_id: str) -> None:
    """媒体类型窗格字段：图片 / 视频 / 自定义 HTML iframe（按需就地写入 pane）。"""
    if pane_type == "image":
        url = str(item.get("url") or "").strip()
        if not url or len(url) > SCREEN_MAX_IMAGE_URL:
            raise ScreenLayoutError(_("Invalid screen pane image url: {}").format(pane_id))
        allowed = _pane_url_allowed(url)
        if not allowed:
            raise ScreenLayoutError(
                _("Screen pane image url must be http(s) or a root-relative path: {}").format(pane_id)
            )
        fit = str(item.get("fit") or "cover").strip()
        if fit not in SCREEN_IMAGE_FITS:
            raise ScreenLayoutError(_("Invalid screen pane image fit: {}").format(pane_id))
        pane["url"] = url
        pane["fit"] = fit

    if pane_type == "video":
        # 视频：http(s) 直链（mp4 / webm 等），不收站内相对路径以外的退化形态
        url = str(item.get("url") or "").strip()
        if not url or len(url) > SCREEN_MAX_IMAGE_URL or not _pane_url_allowed(url):
            raise ScreenLayoutError(_("Invalid screen pane video url: {}").format(pane_id))
        pane["url"] = url
        poster = str(item.get("poster") or "").strip()
        if len(poster) > SCREEN_MAX_IMAGE_URL:
            raise ScreenLayoutError(_("Invalid screen pane video poster: {}").format(pane_id))
        if poster:
            if not _pane_url_allowed(poster):
                raise ScreenLayoutError(_("Invalid screen pane video poster: {}").format(pane_id))
            pane["poster"] = poster
        fit = str(item.get("fit") or "cover").strip()
        if fit not in SCREEN_IMAGE_FITS:
            raise ScreenLayoutError(_("Invalid screen pane video fit: {}").format(pane_id))
        if fit != "cover":
            pane["fit"] = fit
        # 播放行为：缺省「静音 + 循环 + 自动播放」（投屏墙的常态），非缺省才下发
        for field in ("muted", "loop", "autoplay"):
            if item.get(field) is False:
                pane[field] = False

    if pane_type == "html":
        # 自定义 HTML：**只收 http(s) iframe 地址**，不接受原样 HTML（XSS 面为零）
        url = str(item.get("url") or "").strip()
        if not url or len(url) > SCREEN_MAX_IMAGE_URL or not url.startswith(("https://", "http://")):
            raise ScreenLayoutError(_("Invalid screen pane html url: {}").format(pane_id))
        pane["url"] = url
        # 快照封面：iframe 内容无法被前端截图，投屏导出时用这张图代替（可选）
        cover = str(item.get("cover") or "").strip()
        if len(cover) > SCREEN_MAX_IMAGE_URL:
            raise ScreenLayoutError(_("Invalid screen pane image url: {}").format(pane_id))
        if cover:
            if not _pane_url_allowed(cover):
                raise ScreenLayoutError(_("Invalid screen pane image url: {}").format(pane_id))
            pane["cover"] = cover


def _normalize_pane_body(
    item: dict[str, Any],
    index: int,
    known_dashboards: set[str],
    known_datasets: set[str],
) -> dict[str, Any]:
    """窗格公共体（栅格与自由画布共用同一套字段口径）。

    返回 ``{"pk", "type", ...类型专属字段}``（不含坐标）；坐标段（栅格下标 vs 像素）
    与重叠判定由两个 ``normalize_*`` 各自处理——两版只差这两处，类型字段不会分叉。
    """
    pane_type = str(item.get("type") or "dashboard")
    if pane_type not in SCREEN_PANE_TYPES:
        raise ScreenLayoutError(_("Unknown screen pane type: {}").format(pane_type))

    pane_id = str(item.get("pk") or "").strip()
    if not pane_id or len(pane_id) > SCREEN_MAX_PANE_ID:
        raise ScreenLayoutError(_("Invalid screen pane id: {}").format(index + 1))

    pane: dict[str, Any] = {"pk": pane_id, "type": pane_type}

    title = str(item.get("title") or "").strip()
    if len(title) > SCREEN_MAX_TITLE:
        raise ScreenLayoutError(_("Screen pane title is too long: {}").format(pane_id))
    if title:
        pane["title"] = title

    # 旋转：视觉旋转（-180~180 度），0 为缺省不下发（载荷精简 + 旧版字节级兼容）
    rotate = _as_int(item.get("rotate", 0), "rotate")
    if not SCREEN_MIN_ROTATE <= rotate <= SCREEN_MAX_ROTATE:
        raise ScreenLayoutError(
            _("Screen pane rotate must be {}~{}: {}").format(SCREEN_MIN_ROTATE, SCREEN_MAX_ROTATE, pane_id)
        )
    if rotate:
        pane["rotate"] = rotate

    # 入场动画：展示态播放；none 为缺省不下发
    _normalize_pane_animation(item, pane, pane_id)

    _normalize_basic_pane_fields(item, pane, pane_type, pane_id, known_dashboards, known_datasets)
    _normalize_media_pane_fields(item, pane, pane_type, pane_id)

    return pane
