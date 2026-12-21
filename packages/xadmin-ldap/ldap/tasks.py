#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LDAP 同步周期任务入口。

注册范式与 system/tasks/__init__.py 一致：``@shared_task`` + ``@register_as_period_task``
启动时 upsert 到 django_celery_beat；任务内先查 ``LDAP_SYNC_ENABLED``，管理页可
随时停用；手动触发复用周期任务管理页 run 动作（自动获得 TaskExecution 历史）。
任务由本包自有 app（``ldap``）注册；6.0 大版本统一到 ``ldap.tasks.sync_ldap_directory_job``。
"""

from typing import Any

from celery import shared_task

from common.celery.decorator import register_as_period_task
from common.utils import get_logger

logger = get_logger(__name__)

#: 本包自有 celery 任务名 / 周期任务登记名
LDAP_SYNC_TASK_NAME = "ldap.tasks.sync_ldap_directory_job"


@shared_task(name=LDAP_SYNC_TASK_NAME)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="17 * * * *", description="LDAP 目录同步（用户/部门/状态）", module="ldap")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def sync_ldap_directory_job() -> Any:
    from ldap.sync import run_ldap_sync

    summary = run_ldap_sync()
    logger.info("LDAP sync finished: %s", summary)
    return summary


def enqueue_ldap_sync() -> Any:
    """投递一次目录同步（设置页「立即同步」入口），返回 celery 任务句柄。

    与周期任务同一任务体：``LDAP_SYNC_ENABLED`` 关闭时任务内直接跳过，
    摘要落 ``LDAP:sync`` 审计，设置页的同步状态据此回读。
    """
    return sync_ldap_directory_job.delay()
