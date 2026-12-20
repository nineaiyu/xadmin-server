#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""devtools 周期任务：领域事件出箱自动分派（跨进程补投与失败重试）.

出箱自动分派原本只寄生在 web 角色的插件 watcher 线程上；这里补一个周期任务，使非 web 角色
（如只在 celery 进程注册的宿主订阅方）、watcher 关闭时也能出箱。领取有租约围栏、按订阅方
去重，重复执行安全。
"""

from celery import shared_task

from common.celery.decorator import register_as_period_task
from common.utils import get_logger

logger = get_logger(__name__)

#: 周期任务分派间隔（秒）；web 角色另有 watcher 线程按 1 秒节流分派
DISPATCH_INTERVAL_SECONDS = 15
#: 周期任务单轮领取上限
DISPATCH_BATCH = 100


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(  # type: ignore[untyped-decorator]  # 同上：周期任务装饰器无类型存根
    interval=DISPATCH_INTERVAL_SECONDS,
    description="领域事件出箱自动分派（跨进程补投与失败重试；非 web 角色 / watcher 关闭时出箱）",
)
def dispatch_event_outbox_job() -> dict[str, object]:
    """分派一轮出箱事件，返回分派统计（失败不抛出：周期任务下一轮自愈）.

    不绑定功能模块（内核常驻）：出箱 sink 在 ``DevtoolsConfig.ready`` 无条件登记、不随
    ``devtools`` 模块停用而停，排空侧若随模块停注册会回到「只进不出」。
    """

    from devtools.services.event_outbox import maybe_dispatch_outbox

    try:
        return maybe_dispatch_outbox(limit=DISPATCH_BATCH) or {"ok": True, "skipped": True}
    except Exception as exc:  # noqa: BLE001 周期任务失败不得中断 worker：记录后等下一轮重试
        logger.warning("领域事件出箱周期分派失败（下一轮重试）：%s", exc, exc_info=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
