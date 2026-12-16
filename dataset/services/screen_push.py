#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏 / 仪表盘在线展示端的周期推送扫描（自 analysis_tasks 拆分，行为不变）。

beat 每 15s 调用一次（celery 任务入口留在 ``dataset.analysis_tasks``，任务名与 beat
注册名不变），本模块只做「谁该刷」的节流判定：

- 逐屏 / 逐盘一次 Redis 往返完成判定 / 占位 / 时间戳（见 ``ws_screen.claim_screen_push``
  与 ``ws_dashboard.claim_dashboard_push``），不做任何数据集查询；
- 离屏（组内无连接）不触发也不占位，观众上线后能尽快收到首帧；
- 真正的数据聚合在各展示连接内以浏览者自身权限执行（``dataset.screen_data`` /
  ``dataset.dashboard_data``），服务端不做跨用户广播数据。
"""

from typing import Any

from asgiref.sync import async_to_sync

from common.utils import get_logger

logger = get_logger(__name__)


def _group_has_viewers(layer: Any, group: Any) -> bool:
    """组内是否有在线展示连接（get_layers 为自定义 channel layer 扩展）。

    层未提供 get_layers（极简内存层）时保守视为在线：宁可多触发一次空推送，
    也不让观众在节流窗口内收不到数据。
    """
    getter = getattr(layer, "get_layers", None)
    if getter is None:
        return True
    return bool(async_to_sync(getter)(group))


def scan_and_push_screens() -> int:
    """扫描大屏：向「有在线展示端且已到 refresh 周期」的屏投递数据触发事件。

    beat 只做节流判定（逐屏一次 Redis 往返完成判定 / 占位 / 时间戳，见
    ``ws_screen.claim_screen_push``），不做任何数据集查询；离屏（组内无连接）不触发
    也不占位，观众上线后能尽快收到首帧。屏数量小（模板级资源），全表扫描足够。
    """
    from channels.layers import get_channel_layer

    from dataset.models.dataset import Screen
    from dataset.ws_screen import (
        broadcast_screen_data_trigger,
        claim_screen_push,
        screen_group_name,
    )

    layer = get_channel_layer()
    if layer is None:
        return 0
    pushed = 0
    # 只取节流判定所需列：layout/free_layout 等大 JSON 不随扫描整批载入
    for screen in Screen.objects.only("pk", "refresh").iterator():
        try:
            # 先查在线（一次 Redis 往返）：离屏不占位不落键，观众上线后尽快收到首帧
            if not _group_has_viewers(layer, screen_group_name(screen.pk)):
                continue
            # 单次 Redis 往返完成「节流判定 + 占位 + 时间戳」：并发扫描只有一个赢者，
            # 落选者既不广播也不推进时间戳
            if not claim_screen_push(screen):
                continue
            broadcast_screen_data_trigger(screen.pk)
            pushed += 1
        except Exception:  # noqa: BLE001 单屏失败不中断扫描（与报表分发同口径）
            logger.warning("screen data push trigger failed: %s", screen.pk, exc_info=True)
    if pushed:
        logger.info("triggered screen data push for %s screen(s)", pushed)
    return pushed


def scan_and_push_dashboards() -> int:
    """扫描仪表盘：向「有在线观察端且已过节流窗口」的盘投递数据触发事件。

    与大屏同款分工：beat 只做节流判定（逐盘一次 Redis 往返完成判定 / 占位 / 时间戳，
    见 ``ws_dashboard.claim_dashboard_push``），不做任何数据集查询；离盘（组内无连接）
    不触发也不占位，观察者上线后能尽快收到首帧（连接即自推首帧，不依赖本轮触发）。
    """
    from channels.layers import get_channel_layer

    from dataset.models.dataset import Dashboard
    from dataset.ws_dashboard import (
        broadcast_dashboard_data_trigger,
        claim_dashboard_push,
        dashboard_group_name,
    )

    layer = get_channel_layer()
    if layer is None:
        return 0
    pushed = 0
    for dashboard in Dashboard.objects.only("pk").iterator():
        try:
            # 先查在线（一次 Redis 往返）：离盘不占位不落键，观察者上线后能尽快收到首帧
            if not _group_has_viewers(layer, dashboard_group_name(dashboard.pk)):
                continue
            # 单次 Redis 往返完成「节流判定 + 占位 + 时间戳」：并发扫描只有一个赢者
            if not claim_dashboard_push(dashboard.pk):
                continue
            broadcast_dashboard_data_trigger(dashboard.pk)
            pushed += 1
        except Exception:  # noqa: BLE001 单盘失败不中断扫描（与大屏/报表分发同口径）
            logger.warning("dashboard data push trigger failed: %s", dashboard.pk, exc_info=True)
    if pushed:
        logger.info("triggered dashboard data push for %s dashboard(s)", pushed)
    return pushed


__all__ = [
    "scan_and_push_dashboards",
    "scan_and_push_screens",
]
