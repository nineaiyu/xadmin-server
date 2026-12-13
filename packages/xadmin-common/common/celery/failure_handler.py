#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""
Celery 任务失败告警。

通过 task_failure 信号捕获 worker 内的任务异常，经 notifications 通道
（站内信 + 邮件）告知超管；同一任务 60 秒内只告警一次，防止失败风暴刷屏。
"""

import html
import logging
from typing import Any

from celery.signals import task_failure
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from common.contracts import (
    BACKEND,
    SystemMessage,
    SystemMsgSubscription,
    get_active_superuser_queryset,
    register_message,
)

logger = logging.getLogger("xadmin")

FAILURE_THROTTLE_SECONDS = 60
# 通知投递任务自身的失败不再告警，避免告警递归
IGNORE_TASKS = {"notifications.notifications.publish_task"}


@register_message
class TaskFailureMessage(SystemMessage):
    category = "Monitor"
    category_label = _("Monitor")
    message_type_label = _("Celery task failure")

    def __init__(self, task_name: Any, exc: Any, traceback_msg: Any) -> None:
        self.task_name = task_name
        self.exc = exc
        self.traceback_msg = (traceback_msg or "")[-2000:]

    @classmethod
    def template_variables(cls) -> tuple[Any, ...]:
        """模板可引用的业务变量（与 get_template_vars 同源，缺一会由守护测试拦下）。"""
        return ("task_name", "exc", "traceback_msg")

    def get_template_vars(self) -> dict[str, Any]:
        """业务变量取值：模板覆盖层据此渲染 ``{{ task_name }}`` 等细粒度变量。"""
        return {
            "task_name": self.task_name,
            "exc": str(self.exc),
            "traceback_msg": self.traceback_msg,
        }

    def get_html_msg(self) -> dict[str, Any]:
        # 取值与模板变量同源：渠道默认文案与模板覆盖层不会各写一套
        context = self.get_template_vars()
        subject = _("Celery task failure alert: {}").format(context["task_name"])
        # 异常文本可能含用户可控内容：HTML 渠道必须转义（与备份/运维告警同口径）
        message = (
            f"<p>{_('Task')}: <code>{html.escape(str(context['task_name']))}</code></p>"
            f"<p>{_('Error')}: <code>{html.escape(str(context['exc']))}</code></p>"
            f"<pre style='white-space:pre-wrap'>{html.escape(str(context['traceback_msg']))}</pre>"
        )
        return {"subject": subject, "message": message}

    def get_site_msg_msg(self) -> Any:
        info = self.get_html_msg()
        info["level"] = "danger"
        return info

    @classmethod
    def post_insert_to_db(cls, subscription: SystemMsgSubscription) -> None:
        admins = get_active_superuser_queryset()
        subscription.users.add(*admins)
        subscription.receive_backends = [BACKEND.SITE_MSG, BACKEND.EMAIL]
        subscription.save()

    @classmethod
    def gen_test_msg(cls) -> Any:
        return cls("demo_task", "demo exception", "Traceback (demo): task failed")


@task_failure.connect  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def send_task_failure_alert(sender: Any = None, exception: Any = None, traceback: Any = None, **kwargs: Any) -> None:
    task_name = getattr(sender, "name", "") or ""
    if not task_name or task_name in IGNORE_TASKS:
        return

    # 同一任务节流，防止连续失败产生告警风暴
    throttle_key = f"task_failure_alert_{task_name}"
    if not cache.add(throttle_key, 1, FAILURE_THROTTLE_SECONDS):
        return

    try:
        message = TaskFailureMessage(task_name, exception, str(traceback) if traceback else "")
        message.publish(is_async=True)
    except Exception:  # noqa: BLE001 告警链路自身异常不能影响 worker 执行
        # 告警链路自身异常不能影响 worker 执行
        logger.warning("Send task failure alert error", exc_info=True)
