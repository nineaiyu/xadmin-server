#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""异步导入任务实现（逐行 savepoint 导入 + 失败行报告）。

说明：任务函数本体保留在 ``system.tasks``（celery 任务名 = 函数 __module__，
必须保持 ``system.tasks.<name>`` 不变以便既有周期任务登记/日志/告警链路匹配），
本模块只承载实现体。
"""

from typing import Any

from django.db import transaction
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _

from common.core.task_request import bind_view_task_context, build_task_request
from common.local import set_current_request
from common.utils import get_logger
from common.utils.timezone import local_now_display
from task.utils.task_center import TaskCancelled, ensure_not_cancelled, mark_execution_revoked

from ._export import EXPORT_MIME_TYPES

logger = get_logger(__name__)


class _ImportAborted(Exception):
    """失败率超限中止：触发外层事务回滚（成功行一并撤销）。"""


def _upload_import_error_report(record: Any, user: Any, column_titles: Any, errors: Any) -> Any:
    """失败行错误报告落 UploadFile(is_tmp=True)，返回实例。"""
    import os
    import tempfile

    from django.core.files.base import ContentFile

    from file.contracts import UploadFile
    from task.utils.import_report import build_error_report

    fd, tmp_path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        build_error_report(tmp_path, column_titles, errors)
        with open(tmp_path, "rb") as fp:
            content = fp.read()
    finally:
        os.remove(tmp_path)
    filename = f"{record.name}_errors.xlsx"
    upload = UploadFile(
        filename=filename,
        filesize=len(content),
        mime_type=EXPORT_MIME_TYPES["xlsx"],
        is_tmp=True,
        is_upload=False,
        creator=user,
    )
    upload.filepath.save(filename, ContentFile(content), save=False)
    upload.save()
    return upload


def _import_row(view: Any, action_type: Any, row: Any) -> None:
    """单行导入：校验 + 写入，失败抛异常由调用方 savepoint 回滚。"""
    from rest_framework.exceptions import ValidationError

    if action_type == "update":
        instance = view.filter_queryset(view.get_queryset()).filter(pk=row.get("pk")).first()
        if instance is None:
            raise ValidationError(_("Object not found: {}").format(row.get("pk")))
        serializer = view.get_serializer(instance, data=row, partial=True)
    else:
        serializer = view.get_serializer(data=row)
    serializer.is_valid(raise_exception=True)
    if action_type == "update":
        view.perform_update(serializer)
    else:
        view.perform_create(serializer)


def run_async_import(record_id: Any, view_path: Any, user_pk: Any) -> Any:
    """异步执行数据导入：任务内解析源文件，逐行 savepoint 导入并生成失败行报告。

    - 记录状态在任务内推进（PENDING → RUNNING → SUCCESS/FAILURE）；同 pk 的
      TaskExecution 在同步执行（apply/EAGER）时补建，执行历史/增量日志双环境可用；
    - 逐行独立 savepoint：单行失败回滚该行继续下一行；失败率超
      IMPORT_FAIL_RATE_LIMIT（默认 0.5，0=不限制）时中止并回滚全部成功行；
    - 校验/写入复用目标视图的 serializer（字段权限/联动校验同源），
      threadlocal 请求注入保证 creator 信号正常赋值。
    """
    from identity.models import UserInfo
    from task.models.import_ import ImportRecord
    from task.models.task import TaskExecution

    record = ImportRecord.objects.filter(pk=record_id).first()
    if record is None:
        logger.warning("Import record not found: %s", record_id)
        return 0
    if record.status in ImportRecord.TERMINAL_STATUSES:
        # 与异步导出同口径：重投递/人工重放不重复导入（create 动作会逐行建行）
        logger.info("async import skipped (record already %s): %s", record.status, record_id)
        return record.success_rows or 0
    TaskExecution.objects.get_or_create(
        pk=record_id,
        defaults={"name": "system.tasks.async_import_data_task", "args": [record.name], "kwargs": record.params or {}},
    )
    user = UserInfo.objects.filter(pk=user_pk, is_active=True).first() if user_pk else None
    record.status = ImportRecord.Status.RUNNING
    record.save(update_fields=["status", "updated_time"])
    start_time, state = local_now_display(), True
    success_rows = 0
    errors: list[dict[str, Any]] = []
    column_titles: list[str] = []
    total = 0
    aborted, abort_reason = False, None
    try:
        view, rows, column_titles = _prepare_import_rows(record, view_path, user)
        total = len(rows)
        success_rows, errors, aborted, abort_reason = _run_import_rows(record, view, rows)
    except TaskCancelled as exc:
        # 协作式取消：外层事务已回滚，落 REVOKED 终态（不是故障，不 re-raise）
        state = False
        _mark_import_terminated(record, ImportRecord.Status.REVOKED, str(exc), total, revoked=True)
        logger.info("async import cancelled by user: %s", record_id)
    except Exception as exc:  # noqa: BLE001 导入异常统一落 FAILURE 终态后原样抛出
        state = False
        _mark_import_terminated(record, ImportRecord.Status.FAILURE, str(exc), total)
        logger.exception("async import failed: %s", record_id)
        raise
    finally:
        set_current_request(None)

    # 走到这里：解析成功（含失败率中止回滚场景），推进终态与报告
    _finalize_import(
        record,
        user,
        total=total,
        success_rows=success_rows,
        errors=errors,
        column_titles=column_titles,
        aborted=aborted,
        abort_reason=abort_reason,
        start_time=start_time,
        state=state,
    )
    return record.success_rows


def _prepare_import_rows(record: Any, view_path: Any, user: Any) -> Any:
    """装配视图上下文并解析源文件行数据（含 thread-local 请求注入），返回 (view, rows, column_titles)。"""
    if not record.source_file or not record.source_file.filepath:
        raise ValueError(_("Import source file not found"))
    # 对象存储没有本地 .path：统一走存储适配层读取源文件（本地/远端同一入口）。
    from common.storage import storage_open

    source_name = record.source_file.filepath.name

    view_cls = import_string(view_path)
    view = view_cls()

    # 显式请求上下文（不再重放 WSGIRequest）：五个契约集中在 task_request 装配点，
    # 契约清单与守护测试见 packages/xadmin-common/common/core/task_request.py
    request = build_task_request(method="POST", path=record.path or "/", user=user)
    drf_request = bind_view_task_context(view, request, action="import_data")
    # 契约 5：thread-local 请求（creator 信号赋值 + 操作审计 request_uuid），出口处清理
    set_current_request(drf_request)

    # 行数据在 action 内已由文件解析器解析并序列化为 JSON（与同步导入同一条解析链）
    import json

    with storage_open(source_name, "rb") as fp:
        rows = json.loads(fp.read().decode("utf-8"))
    column_titles = (record.params or {}).get("column_titles") or []
    if rows:
        # 自关联依赖拓扑排序（与同步导入 import_data 同口径，父行先建）
        from common.core.url_inventory import has_self_fields, topological_sort

        self_field = has_self_fields(view.get_queryset().model, rows[0].keys())
        if self_field:
            rows = topological_sort(rows, parent=self_field)
    return view, rows, column_titles


def _run_import_rows(record: Any, view: Any, rows: Any) -> Any:
    """逐行 savepoint 导入，返回 (success_rows, errors, aborted, abort_reason)。"""
    from common.core.config import SysConfig
    from task.utils.task_progress import KIND_IMPORT, update_progress

    fail_rate_limit = SysConfig.IMPORT_FAIL_RATE_LIMIT
    errors: list[dict[str, Any]] = []
    success_rows = 0
    aborted, abort_reason = False, None
    total = len(rows)
    # 运行期进度走缓存通道：本循环包在外层事务里，事务提交前其他连接读不到
    # 库内进度（见 task/utils/import_progress 模块说明），因此不写库、只写缓存
    last_percent = -1
    try:
        with transaction.atomic():
            for idx, row in enumerate(rows, start=1):
                # 协作式取消：逐行循环即安全点，取消触发外层事务回滚
                ensure_not_cancelled(record.pk)
                try:
                    with transaction.atomic():
                        _import_row(view, record.action, row)
                    success_rows += 1
                except Exception as exc:  # noqa: BLE001 单行错误逐行收集，不中断整批导入
                    errors.append(
                        {
                            "row": idx,
                            "values": {str(k): row.get(k) for k in row},
                            "error": str(exc)[:500],
                        }
                    )
                    if fail_rate_limit and fail_rate_limit > 0 and failed_rate(errors, total) > fail_rate_limit:
                        aborted = True
                        abort_reason = _("Aborted: failure rate exceeds limit ({}/{} rows failed)").format(
                            len(errors), total
                        )
                        break
                # 分批上报进度（1% 粒度 统一助手：导入运行期走缓存通道），供下载中心进度条展示
                percent = int(idx / max(total, 1) * 100)
                if percent != last_percent:
                    last_percent = percent
                    update_progress(KIND_IMPORT, record.pk, percent)
            if aborted:
                # 外层事务回滚：已写入的成功行一并撤销
                raise _ImportAborted(abort_reason)
    except _ImportAborted:
        pass
    return success_rows, errors, aborted, abort_reason


def _mark_import_terminated(record: Any, status: Any, message: Any, total: Any, *, revoked: Any = False) -> None:
    """异常/取消路径的终态落库 + 运行期进度清理（REVOKED 额外标记执行记录）。"""
    from task.utils.import_progress import clear_import_progress

    record.status = status
    record.error = message[:2000]
    record.total = record.total or total
    record.save(update_fields=["status", "error", "total", "updated_time"])
    clear_import_progress(record.pk)
    if revoked:
        mark_execution_revoked(record.pk)


def _finalize_import(
    record: Any,
    user: Any,
    *,
    total: Any,
    success_rows: Any,
    errors: Any,
    column_titles: Any,
    aborted: Any,
    abort_reason: Any,
    start_time: Any,
    state: Any,
) -> None:
    """成功路径的终态推进：结果落库 + 失败行报告 + 站内通知（原尾部块）。"""
    from common.notifications import ImportDataMessage
    from task.models.import_ import ImportRecord
    from task.utils.import_progress import clear_import_progress

    # 失败率超限中止走正常返回路径（aborted=True，外层事务已回滚，成功行归零），
    # 通知必须按失败口径——否则站内信标题/颜色写「操作成功」而记录是 FAILURE
    succeeded = bool(state) and not aborted
    try:
        record.total = total
        record.success_rows = 0 if aborted else success_rows
        record.failed_rows = len(errors)
        if aborted:
            record.status = ImportRecord.Status.FAILURE
            record.error = abort_reason
        else:
            record.status = ImportRecord.Status.SUCCESS
            record.progress = 100
            record.error = None
        if errors and column_titles:
            record.error_report = _upload_import_error_report(record, user, column_titles, errors)
        record.save(
            update_fields=[
                "total",
                "success_rows",
                "failed_rows",
                "status",
                "progress",
                "error",
                "error_report",
                "updated_time",
            ]
        )
        logger.info(
            "async import done: total %s, success %s, failed %s, aborted %s",
            total,
            record.success_rows,
            record.failed_rows,
            aborted,
        )
    except Exception:  # noqa: BLE001 终态收尾失败须记录并原样抛出
        logger.exception("async import finalize failed: %s", record.pk)
        raise
    finally:
        # 终态已落库，清掉运行期缓存进度（序列化器 RUNNING 时才读缓存）
        clear_import_progress(record.pk)
        if user:
            try:
                ImportDataMessage(
                    user,
                    {
                        "task_name": record.name,
                        "view_doc": record.module or record.name,
                        "state": succeeded,
                        "status": _("Operation successful") if succeeded else _("Operation failed"),
                        "tasks": [
                            {
                                "task_id": str(record.pk),
                                "start_time": start_time,
                                "end_time": local_now_display(),
                                "result": record.error
                                or _("Imported {} rows, {} failed").format(record.success_rows, record.failed_rows),
                            }
                        ],
                    },
                ).publish()
            except Exception:  # noqa: BLE001 导入完成通知失败不影响导入结果
                logger.warning("Send import data message failed", exc_info=True)


def failed_rate(errors: Any, total: Any) -> Any:
    """当前失败率（total 防零）。"""
    return len(errors) / max(total, 1)
