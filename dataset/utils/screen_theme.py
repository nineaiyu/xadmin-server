#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏主题（theme / theme_color）归一化。

自 ``screen_layout`` 拆出（文件行数门禁）：主题不属于画布窗格载荷，但校验失败
仍与窗格同通道回 ``ScreenLayoutError``，序列化器统一转 400。
"""

import re
from typing import Any

from django.utils.translation import gettext_lazy as _

from dataset.utils.screen_layout import ScreenLayoutError

#: 大屏主题取值（与 ``Screen.ScreenTheme`` 同值；本模块刻意不依赖模型）
SCREEN_THEMES = ("dark", "light", "auto")
#: 大屏主题色：三/六位 hex（`#rgb` / `#rrggbb`），空串 = 跟随站点主色
SCREEN_THEME_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_screen_theme(raw: Any) -> str:
    """大屏主题归一化：空值回落 ``dark``（存量观感），白名单外拒绝。"""
    if raw is None:
        return SCREEN_THEMES[0]
    value = str(raw).strip().lower()
    if not value:
        return SCREEN_THEMES[0]
    if value not in SCREEN_THEMES:
        raise ScreenLayoutError(_("Invalid screen theme: {}").format(value))
    return value


def normalize_screen_theme_color(raw: Any) -> str:
    """大屏主题色归一化：空值 = 跟随站点主色；``#rgb`` 展开为小写 ``#rrggbb``。

    只收 hex（``#rgb`` / ``#rrggbb``）：主题色最终写进 CSS 主色令牌，收 rgb()/hsl()
    之类形态会让「同一份配置在不同浏览器解析出不同色」。
    """
    if raw is None:
        return ""
    value = str(raw).strip()
    if not value:
        return ""
    if not SCREEN_THEME_COLOR_RE.match(value):
        raise ScreenLayoutError(_("Invalid screen theme color: {}").format(value))
    value = value.lower()
    if len(value) == 4:
        value = "#" + "".join(char * 2 for char in value[1:])
    return value
