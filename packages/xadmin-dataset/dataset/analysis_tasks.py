#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""定时报表调度任务：分发扫描 + 执行渲染 + 多渠道送达（邮件 + IM）。

- 分发器每分钟跑一次派发三档报表（send_time 精确到分钟）与 cron 报表；到期判定 /
  派发占位 / 预创建下载中心记录在 :mod:`dataset.services.report_dispatch`（本模块按
  ``__all__`` 原样再导出，既有 import 路径不变）；
- 执行以**创建者**权限上下文运行数据集（menu 上下文为空 ⇒ 仅未绑菜单的全局
  授权生效，fail-closed 语义不变）；产物复用下载中心：派发方预创建 ExportRecord
  （pk == celery task_id 契约），xlsx 渲染后经 task 域统一导出服务落 UploadFile 并挂
  record（MIME/进度/取消协议与异步导出同源，见 task.services._export）；
- 投递按 `notify_channels` 逐渠道独立执行（空 = 仅邮件）：邮件携带附件，IM 为文本消息；
  任一渠道失败仅记 error 与交付状态，不回滚产物；渲染与投递实现见
  :mod:`dataset.report_render`；
- 大屏 / 仪表盘周期推送（``push_screen_data`` / ``push_dashboard_data``）的扫描判定在
  :mod:`dataset.services.screen_push`，本模块只保留 beat 任务入口。

celery 任务入口一律留在本模块：celery 任务名与 beat 周期任务注册名都是
``dataset.analysis_tasks.<函数名>``，把任务函数搬走会改动库里已注册的调度名。
"""

from typing import Any

from celery import shared_task
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from common.celery.decorator import register_as_period_task
from common.utils import get_logger
from dataset.report_render import (
    REPORT_SCAN_FIELDS,
    _deliver_email,
    _deliver_im,
    _render_workbook,
    report_notify_channels,
)
from dataset.services.report_dispatch import (
    REPORT_DISPATCH_CLAIM_TTL,
    _dispatch_report,
    _last_cron_hit,
    _parse_send_time,
    _precreate_record,
    _three_tier_due_at,
    claim_report_dispatch,
    last_due_at,
    release_report_dispatch,
    report_dispatch_claim_key,
    report_due,
)
from dataset.services.screen_push import (
    _group_has_viewers,
    scan_and_push_dashboards,
    scan_and_push_screens,
)

logger = get_logger(__name__)

# 公开面：本模块定义的任务入口 + 从拆分模块原样再导出的兼容名（既有 import 路径不变）。
# 下划线开头的名字是历史私有名（任务中心 / 测试直接取用），一并登记以保持显式再导出。
__all__ = [
    "REPORT_DISPATCH_CLAIM_TTL",
    "REPORT_SCAN_FIELDS",
    "_deliver_email",
    "_deliver_im",
    "_dispatch_report",
    "_group_has_viewers",
    "_last_cron_hit",
    "_parse_send_time",
    "_precreate_record",
    "_render_workbook",
    "_three_tier_due_at",
    "claim_report_dispatch",
    "dispatch_cron_reports",
    "dispatch_scheduled_reports",
    "last_due_at",
    "push_dashboard_data",
    "push_screen_data",
    "release_report_dispatch",
    "report_dispatch_claim_key",
    "report_due",
    "report_notify_channels",
    "run_scheduled_report",
    "schedule_report_run",
]


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="* * * * *", description="定时报表调度分发", module="analysis")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def dispatch_scheduled_reports() -> Any:
    """每分钟扫描 active 报表并派发到期的执行任务（三档频次；cron 报表由同频任务负责）。"""
    from dataset.models.dataset import Report

    dispatched = 0
    for report in (
        Report.objects.filter(is_active=True, cron_expression="")
        .select_related("creator")
        .only(*REPORT_SCAN_FIELDS)
        .iterator()
    ):
        try:
            if not report_due(report):
                continue
        except Exception:  # noqa: BLE001 单条判定异常不中断扫描
            logger.warning("report schedule check failed: %s", report.pk, exc_info=True)
            continue
        try:
            if _dispatch_report(report):
                dispatched += 1
        except Exception:  # noqa: BLE001 单条派发异常不中断扫描
            logger.warning("report dispatch failed: %s", report.pk, exc_info=True)
    if dispatched:
        logger.info("dispatched %s scheduled report(s)", dispatched)
    return dispatched


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(crontab="* * * * *", description="定时报表 cron 表达式调度分发", module="analysis")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def dispatch_cron_reports() -> Any:
    """每分钟扫描带 cron 表达式的 active 报表并派发（三档报表由同频任务负责，职责互斥）。"""
    from dataset.models.dataset import Report

    dispatched = 0
    for report in (
        Report.objects.filter(is_active=True)
        .exclude(cron_expression="")
        .select_related("creator")
        .only(*REPORT_SCAN_FIELDS)
        .iterator()
    ):
        try:
            if not report_due(report):
                continue
        except Exception:  # noqa: BLE001 单条判定异常不中断扫描
            logger.warning("report cron check failed: %s", report.pk, exc_info=True)
            continue
        try:
            if _dispatch_report(report):
                dispatched += 1
        except Exception:  # noqa: BLE001 单条派发异常不中断扫描
            logger.warning("report cron dispatch failed: %s", report.pk, exc_info=True)
    if dispatched:
        logger.info("dispatched %s cron scheduled report(s)", dispatched)
    return dispatched


@shared_task(bind=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def run_scheduled_report(
    self: Any, report_id: str, bookkeep_schedule: bool = True, dispatch_claim: bool = False
) -> Any:
    """执行单个报表：数据集渲染 xlsx → ExportRecord（下载中心）→ 邮件附件。

    task_id == 预创建 ExportRecord.pk（CeleryTaskRecordModel 契约）。产物落库、
    进度与取消协议与异步导出同源（task.services 统一导出服务）。

    ``bookkeep_schedule``：调度簿记开关。last_run_at 是到期判定的「上次执行时刻」
    （见 report_due），只有调度派发链路（缺省 True）才推进它；手动运行（run 动作 /
    任务中心重跑传 False）恰好落在到期点与派发扫描之间时，若推进 last_run_at 会
    吞掉当期投递——last_status 照常写入，用户仍能看到本次结果。

    ``dispatch_claim``：本任务由调度扫描派发时置 True——执行结束（成功 / 失败 /
    取消）释放派发占位，使下一期扫描可正常派发；手动运行不占位故不释放。
    """
    try:
        return _run_scheduled_report(self, report_id, bookkeep_schedule)
    finally:
        if dispatch_claim:
            release_report_dispatch(report_id)


def _run_scheduled_report(self: Any, report_id: str, bookkeep_schedule: bool) -> Any:
    """``run_scheduled_report`` 的执行体（派发占位释放由外层 finally 统一收敛）。"""
    from dataset.models.dataset import Report
    from task.contracts import (
        KIND_REPORT,
        ExportRecord,
        TaskCancelled,
        mark_execution_revoked,
        persist_export_artifact,
        update_progress,
    )
    from task.models.task import TaskExecution

    record = ExportRecord.objects.filter(pk=self.request.id).first()
    report = Report.objects.filter(pk=report_id).select_related("dataset", "creator").first()
    if record is None or report is None:
        logger.warning("scheduled report record/report missing: %s", report_id)
        return 0
    # 真实投递由 after_task_publish 自动记账；同步执行（apply/EAGER）不发该信号，此处补齐，
    # 保证执行历史页与增量日志在两种环境下都可用（与异步导出/导入链同口径）
    TaskExecution.objects.get_or_create(
        pk=record.pk,
        defaults={"name": "dataset.analysis_tasks.run_scheduled_report", "kwargs": {"report_id": str(report.pk)}},
    )

    record.status = ExportRecord.Status.RUNNING
    record.save(update_fields=["status", "updated_time"])
    user = report.creator

    def bookkeep(status: str) -> None:
        """last_status 必写（用户可见的最近一次结果）；last_run_at 仅调度链路推进。"""
        update_fields = ["last_status", "updated_time"]
        if bookkeep_schedule:
            report.last_run_at = timezone.now()
            update_fields.append("last_run_at")
        report.last_status = status
        report.save(update_fields=update_fields)

    # 执行侧 fail-closed 复核：数据集可见性可能在建单后被改（personal 化 / 转移
    # 创建者），调度链路不经过 run 动作的前置校验，必须在这里再判一次。判定为
    # 配置态问题（非瞬时故障）：记 FAILURE 后正常返回，不进入重试/告警风暴。
    from dataset.utils.dataset import dataset_visible_to
    from file.contracts import sanitize_filename  # report.name 用户可控：产物/附件名净化，防路径分隔符

    if not dataset_visible_to(user, report.dataset_id):
        detail = str(_("The dataset is not visible to the report creator, run cancelled"))
        record.status = ExportRecord.Status.FAILURE
        record.error = detail
        record.save(update_fields=["status", "error", "updated_time"])
        bookkeep("FAILURE")
        logger.warning("scheduled report dataset invisible to creator: %s", report.pk)
        return 0

    try:
        # 统一进度：报表此前只有终态 100，此处补中间里程碑（查询 → 渲染 → 落盘）；
        # 里程碑即协作式取消安全点，取消检查须在 try 内由 TaskCancelled 分支收敛
        update_progress(KIND_REPORT, record.pk, 20, stage=_("Querying dataset"))
        content, rows = _render_workbook(report, user)
        update_progress(KIND_REPORT, record.pk, 80, stage=_("Rendering workbook"))
        filename = f"{sanitize_filename(report.name)}-{timezone.localtime():%Y%m%d%H%M}.xlsx"
        persist_export_artifact(record, filename, content, user=user)
        record.rows = rows
        record.status = ExportRecord.Status.SUCCESS
        record.progress = 100
        record.save(update_fields=["file", "rows", "status", "progress", "updated_time"])

        errors = []
        channels = report_notify_channels(report)
        if "email" in channels:
            try:
                _deliver_email(report, filename, content, rows)
            except Exception as exc:  # noqa: BLE001 邮件失败不回滚产物
                errors.append(f"email: {exc}")
                logger.warning("scheduled report email failed: %s", report.pk, exc_info=True)
        errors.extend(_deliver_im(report, rows))
        bookkeep("SUCCESS" if not errors else "SUCCESS_WITH_DELIVERY_ERROR")
        record.error = "; ".join(errors)[:2000] if errors else None
        record.save(update_fields=["error", "updated_time"])
        logger.info("scheduled report done: %s rows=%s channels=%s", report.pk, rows, channels)
        return rows
    except TaskCancelled as exc:
        # 协作式取消（取消检查在 update_progress 里程碑内）：与异步导出同口径收敛为
        # REVOKED 终态——不是故障，不 re-raise（避免用户取消触发 task_failure 告警）
        record.status = ExportRecord.Status.REVOKED
        record.error = str(exc)[:2000]
        record.save(update_fields=["status", "error", "updated_time"])
        mark_execution_revoked(record.pk)
        logger.info("scheduled report cancelled by user: %s", record.pk)
        return 0
    except Exception as exc:  # noqa: BLE001 执行异常统一落失败态、记账后原样抛出
        record.status = ExportRecord.Status.FAILURE
        record.error = str(exc)[:2000]
        record.save(update_fields=["status", "error", "updated_time"])
        bookkeep("FAILURE")
        logger.warning("scheduled report failed: %s", report.pk, exc_info=True)
        raise


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def schedule_report_run(report_id: str) -> Any:
    """立即运行入口（管理页 run 动作）：预创建 ExportRecord 并按契约派发。

    手动运行属触发即执行，不推进调度簿记 last_run_at（到期判定不受影响，
    恰好落在到期点上的期次仍会被分发扫描投递）；last_status 照常写。
    """
    from django.db import transaction

    from dataset.models.dataset import Report

    report = Report.objects.filter(pk=report_id).first()
    if report is None:
        return ""
    task_id = _precreate_record(report)

    def _dispatch() -> None:
        run_scheduled_report.apply_async(
            kwargs={"report_id": str(report.pk), "bookkeep_schedule": False}, task_id=task_id
        )

    # 记录与任务投递必须按序可见：ATOMIC_REQUESTS 下记录随请求事务提交，
    # 先投递会让 worker 读到「记录不存在」直接返回 0，下载中心永久 PENDING
    transaction.on_commit(_dispatch)
    return task_id


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(interval=15, description="大屏在线展示端周期数据推送", module="analysis")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def push_screen_data() -> Any:
    """扫描大屏：向「有在线展示端且已到 refresh 周期」的屏投递数据触发事件。

    节流判定与扫描实现见 :func:`dataset.services.screen_push.scan_and_push_screens`；
    本函数只是 beat 入口（任务名即调度名，不随实现模块迁移而改变）。
    """
    return scan_and_push_screens()


@shared_task  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
@register_as_period_task(interval=15, description="仪表盘在线观察端周期数据推送", module="analysis")  # type: ignore[untyped-decorator]  # 第三方装饰器无类型存根
def push_dashboard_data() -> Any:
    """扫描仪表盘：向「有在线观察端且已过节流窗口」的盘投递数据触发事件。

    节流判定与扫描实现见 :func:`dataset.services.screen_push.scan_and_push_dashboards`；
    本函数只是 beat 入口（任务名即调度名，不随实现模块迁移而改变）。
    """
    return scan_and_push_dashboards()
