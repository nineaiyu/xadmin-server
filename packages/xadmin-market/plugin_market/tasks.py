#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场周期任务：定时刷新全部启用插件源（默认 6 小时）.

间隔由 ``XADMIN_PLUGIN_MARKET_REFRESH_SECONDS`` 覆盖，``0`` 关闭自动刷新（仍可手动刷新）；
模块 ``plugin_market`` 停用时跳过（装饰器 ``module`` 同步不注册周期任务）。
"""

from __future__ import annotations

import os
from typing import Any

from celery import shared_task

from common.celery.decorator import register_as_period_task
from common.utils import get_logger

logger = get_logger(__name__)

REFRESH_SECONDS_ENV = "XADMIN_PLUGIN_MARKET_REFRESH_SECONDS"
DEFAULT_REFRESH_SECONDS = 21600


def refresh_interval_seconds() -> int:
    """当前配置的刷新间隔（秒；非法值回退默认 21600，0 表示关闭自动刷新）。"""

    raw = os.environ.get(REFRESH_SECONDS_ENV, "").strip()
    if raw.isdigit():
        return int(raw)
    return DEFAULT_REFRESH_SECONDS


def _period_interval() -> int:
    """周期任务注册间隔（0 关闭时仍注册默认间隔，由任务体跳过执行）。"""

    return refresh_interval_seconds() or DEFAULT_REFRESH_SECONDS


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(  # type: ignore[untyped-decorator]  # 同上：周期任务装饰器无类型存根
    interval=_period_interval(),
    description="刷新插件市场全部启用插件源（默认 6 小时；XADMIN_PLUGIN_MARKET_REFRESH_SECONDS=0 关闭自动刷新）",
    module="plugin_market",
)
def refresh_plugin_market_sources_job() -> dict[str, Any]:
    """刷新全部启用插件源，返回刷新统计（失败不抛出：周期任务下一轮自愈）。"""

    from common.core.modules import is_module_enabled

    if not is_module_enabled("plugin_market"):
        return {"ok": True, "skipped": True, "reason": "module_disabled"}
    if refresh_interval_seconds() <= 0:
        return {"ok": True, "skipped": True, "reason": "refresh_disabled"}
    try:
        from plugin_market.services.catalog_refresh import refresh_all_sources

        return refresh_all_sources()
    except Exception as exc:  # noqa: BLE001 周期任务失败不得中断 worker：记录后等下一轮重试
        logger.warning("刷新插件市场源失败（下一轮重试）：%s", exc, exc_info=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
