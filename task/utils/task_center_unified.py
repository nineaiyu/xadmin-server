#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""任务中心统一聚合视图（任务/导出/导入三源合并，自 task_center 拆分，行为不变）。"""

import hashlib
from typing import Any

from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _

from common.core.package.availability import is_package_enabled
from common.utils import get_logger
from task.utils.task_center import (
    ACTIVE_STATUSES,
    MAX_UNIFIED_ROWS,
    REPORT_MODULE,
    TYPE_EXPORT,
    TYPE_IMPORT,
    TYPE_TASK,
    UNIFIED_TYPES,
    request_cancel,
)

logger = get_logger(__name__)

# 统一列表三类记录各一次全量 COUNT：任务中心首屏常被反复打开/轮询，
# 10s 短缓存与审批待办同口径；取消/重跑后的状态变化最多滞后一个 TTL。
TASK_CENTER_COUNT_CACHE_TTL = 10


# --------------------------------------------------------------- 统一视图


def _owner_filter(queryset: Any, user: Any) -> Any:
    """数据域与下载中心一致：超管全量，其余只看自己创建的记录。"""
    if getattr(user, "is_superuser", False):
        return queryset
    return queryset.filter(creator=user)


def _time_filters(queryset: Any, start: Any, end: Any) -> Any:
    if start:
        queryset = queryset.filter(created_time__gte=start)
    if end:
        queryset = queryset.filter(created_time__lte=end)
    return queryset


def _count_cached(queryset: Any, kind: str, user: Any, token: str) -> int:
    """按（用户 + 过滤条件 + 类型）缓存总数：过滤条件不同不能共用键。"""
    key = f"task_center_counts_{token}_{kind}_{user.pk}"
    cached = cache.get(key)
    if cached is None:
        cached = queryset.count()
        cache.set(key, cached, TASK_CENTER_COUNT_CACHE_TTL)
    return int(cached)


def progress_of(record: Any, kind: str) -> Any:
    """记录进度（0-100；任务执行无进度语义返回 None）。"""
    if kind == TYPE_TASK:
        return None
    if kind == TYPE_IMPORT and record.status == "RUNNING":
        from task.utils.import_progress import get_import_progress

        cached = get_import_progress(record.pk)
        if cached is not None:
            return int(cached)
    return int(getattr(record, "progress", 0) or 0)


def _creator_name(record: Any) -> str:
    creator = getattr(record, "creator", None)
    return str(getattr(creator, "username", "") or "")


def _iso(value: Any) -> Any:
    return value.isoformat() if value else None


def _stage_of(record: Any) -> str:
    """阶段描述（统一进度助手写入；任务执行无阶段语义返回空串）。"""
    return str(getattr(record, "stage", "") or "")


def _task_row(record: Any) -> dict[str, Any]:
    time_cost = record.time_cost
    return {
        "type": TYPE_TASK,
        "pk": str(record.pk),
        "name": str(record.name or ""),
        "module": "",
        # 执行历史无「来源模块」，所属定时任务单独成列（对手动执行留空）
        "periodic_task": str(getattr(record.periodic_task, "name", "") or ""),
        "status": str(record.status),
        "progress": progress_of(record, TYPE_TASK),
        "stage": _stage_of(record),
        "time_cost": round(time_cost, 3) if time_cost is not None else None,
        "creator": _creator_name(record),
        "created_time": _iso(record.created_time),
        "finished_time": _iso(record.date_finished),
        "error": "",
        "has_file": False,
        "can_cancel": str(record.status) in ACTIVE_STATUSES,
        "can_rerun": False,
        # 执行历史可在本页清理；产物记录（导出/导入）的删除仍在下载中心
        "can_delete": True,
    }


def _export_row(record: Any) -> dict[str, Any]:
    return {
        "type": TYPE_EXPORT,
        "pk": str(record.pk),
        "name": str(record.name or ""),
        "module": str(record.module or ""),
        "status": str(record.status),
        "progress": progress_of(record, TYPE_EXPORT),
        "stage": _stage_of(record),
        "creator": _creator_name(record),
        "created_time": _iso(record.created_time),
        "finished_time": _iso(record.updated_time) if str(record.status) not in ACTIVE_STATUSES else None,
        "error": str(record.error or "")[:500],
        "has_file": bool(record.file_id),
        "periodic_task": "",
        "time_cost": None,
        "can_cancel": str(record.status) in ACTIVE_STATUSES,
        "can_rerun": str(record.status) not in ACTIVE_STATUSES,
        "can_delete": False,
    }


def _import_row(record: Any) -> dict[str, Any]:
    return {
        "type": TYPE_IMPORT,
        "pk": str(record.pk),
        "name": str(record.name or ""),
        "module": str(record.module or ""),
        "status": str(record.status),
        "progress": progress_of(record, TYPE_IMPORT),
        "stage": _stage_of(record),
        "creator": _creator_name(record),
        "created_time": _iso(record.created_time),
        "finished_time": _iso(record.updated_time) if str(record.status) not in ACTIVE_STATUSES else None,
        "error": str(record.error or "")[:500],
        "has_file": bool(record.error_report_id),
        "total": record.total,
        "success_rows": record.success_rows,
        "failed_rows": record.failed_rows,
        "periodic_task": "",
        "time_cost": None,
        "can_cancel": str(record.status) in ACTIVE_STATUSES,
        "can_rerun": bool(record.source_file_id) and str(record.status) not in ACTIVE_STATUSES,
        "can_delete": False,
    }


def unified_rows(
    user: Any,
    *,
    types: Any = None,
    status: Any = "",
    keyword: Any = "",
    creator: Any = "",
    start: Any = None,
    end: Any = None,
    page: Any = 1,
    size: Any = 15,
) -> Any:
    """跨类型合并的任务行（按创建时间倒序 + 分页）。

    每类型先按各类型过滤条件取候选窗口（上限 ``MAX_UNIFIED_ROWS``）再合并排序，
    避免为统一视图引入第四张表或跨库 JOIN。
    """
    from django.db.models import Exists, OuterRef, Q

    from task.models.export import ExportRecord
    from task.models.import_ import ImportRecord
    from task.models.task import TaskExecution

    kinds = list(dict.fromkeys(kind for kind in (types or UNIFIED_TYPES) if kind in UNIFIED_TYPES))
    page = max(1, int(page or 1))
    size = max(1, min(int(size or 15), 100))
    # 每类型取数窗口 = 已翻过的页数 × 页大小：合并后第 N 页的行必然落在各自类型
    # 前 N×size 行内（各类型自身按创建时间倒序），无需全表扫描即可保证分页正确性
    window = min(MAX_UNIFIED_ROWS, page * size)
    count_token = hashlib.sha256(repr((tuple(kinds), start, end, status, keyword, creator)).encode()).hexdigest()[:16]

    def _filtered(queryset: Any, keyword_q: Any) -> Any:
        queryset = _time_filters(_owner_filter(queryset, user), start, end)
        if status:
            queryset = queryset.filter(status=status)
        if keyword:
            queryset = queryset.filter(keyword_q)
        if creator:
            queryset = queryset.filter(creator__username__icontains=creator)
        return queryset.order_by("-created_time")

    rows = []
    total = 0
    if TYPE_TASK in kinds:
        # 同一主键契约：导出/导入记录投递时会自动补建同 pk 的 TaskExecution
        # （pk = celery task_id），这部分执行历史已由产物行承载 —— 统一视图按 pk
        # 排除，否则同一个任务会显示两行（「任务」+「导出/导入」）。
        product_exists = Exists(ExportRecord.objects.filter(pk=OuterRef("pk"))) | Exists(
            ImportRecord.objects.filter(pk=OuterRef("pk"))
        )
        queryset = _filtered(
            TaskExecution.objects.annotate(_has_product=product_exists).filter(_has_product=False),
            Q(name__icontains=keyword) | Q(periodic_task__name__icontains=keyword),
        )
        total += _count_cached(queryset, TYPE_TASK, user, count_token)
        rows += [_task_row(row) for row in queryset.select_related("periodic_task", "creator")[:window]]
    if TYPE_EXPORT in kinds:
        queryset = _filtered(
            ExportRecord.objects.all(),
            Q(name__icontains=keyword) | Q(module__icontains=keyword),
        )
        total += _count_cached(queryset, TYPE_EXPORT, user, count_token)
        rows += [_export_row(row) for row in queryset.select_related("creator", "file")[:window]]
    if TYPE_IMPORT in kinds:
        queryset = _filtered(
            ImportRecord.objects.all(),
            Q(name__icontains=keyword) | Q(module__icontains=keyword),
        )
        total += _count_cached(queryset, TYPE_IMPORT, user, count_token)
        rows += [_import_row(row) for row in queryset.select_related("creator", "source_file")[:window]]
    rows.sort(key=lambda row: row["created_time"] or timezone.now(), reverse=True)
    offset = (page - 1) * size
    return rows[offset : offset + size], total


# --------------------------------------------------------------- 取消


def _fetch(user: Any, kind: str, pk: str) -> Any:
    from task.models.export import ExportRecord
    from task.models.import_ import ImportRecord
    from task.models.task import TaskExecution

    # kind → 模型是动态映射，统一按 Any 处理（三张表字段形状不同，逐分支标注只会
    # 制造联合类型噪声，调用处仅用 objects 查询集）
    model: Any = {TYPE_TASK: TaskExecution, TYPE_EXPORT: ExportRecord, TYPE_IMPORT: ImportRecord}.get(kind)
    if model is None:
        return None
    try:
        return _owner_filter(model.objects.all(), user).filter(pk=pk).first()
    except (ValueError, TypeError, DjangoValidationError):
        # 主键形态非法（如 UUID 表收到非 UUID 串）：按「不可达」处理，不抛 500
        return None


def cancel_record(user: Any, kind: str, pk: str) -> dict[str, Any]:
    """取消记录（幂等）：返回 ``{ok, detail}``。"""
    from server.celery import app

    record = _fetch(user, kind, pk)
    if record is None:
        return {"ok": False, "detail": str(_("The task does not exist or you do not have permission to access it"))}
    status = str(getattr(record, "status", ""))
    if status not in ACTIVE_STATUSES:
        return {"ok": True, "detail": str(_("The task is already finished"))}
    request_cancel(record.pk)
    try:
        app.control.revoke(str(record.pk), terminate=False)
    except Exception:  # noqa: BLE001 broker 不可达只影响协作式取消的即时性
        logger.warning("revoke celery task failed: %s", record.pk, exc_info=True)
    if status == "PENDING":
        # 尚未被 worker 取走：直接落终态（无需等协作点）
        record.status = "REVOKED"
        update_fields = ["status", "updated_time"]
        if hasattr(record, "date_finished"):
            record.date_finished = timezone.now()
            update_fields.append("date_finished")
        if hasattr(record, "progress"):
            update_fields.append("progress")
        record.save(update_fields=update_fields)
        # 同 pk 的统一执行记录一并收口：否则任务中心/健康度仍把它算作待执行
        from task.utils.task_center import mark_execution_revoked

        mark_execution_revoked(record.pk)
        # 定时报表的派发占位在任务执行体的 finally 里释放；PENDING 态被取消时
        # 执行体不会运行，占位会一直挂到 TTL（最长 32 分钟）挡住后续期次。
        if kind == TYPE_EXPORT and getattr(record, "module", "") == "Report":
            report_id = (getattr(record, "params", None) or {}).get("report_id")
            if report_id and is_package_enabled("dataset"):
                from dataset.analysis_tasks import release_report_dispatch

                release_report_dispatch(report_id)
        return {"ok": True, "detail": str(_("Task cancelled"))}
    return {"ok": True, "detail": str(_("Stop requested; it takes effect at the next safe point"))}


# --------------------------------------------------------------- 重跑


def resolve_view_path(url_path: str) -> str:
    """记录里的请求路径 → 视图类点分路径（重跑复用同一视图重放链路）。"""
    from django.urls import Resolver404, resolve

    path = str(url_path or "").split("?", 1)[0]
    if not path:
        return ""
    try:
        match = resolve(path)
    except Resolver404:
        return ""
    view_cls = getattr(getattr(match, "func", None), "cls", None)
    if view_cls is None:
        return ""
    return f"{view_cls.__module__}.{view_cls.__name__}"


def _dispatch(task: Any, args: Any = None, kwargs: Any = None, task_id: Any = None, on_error: Any = None) -> Any:
    """派发任务：EAGER（测试/E2E）走同步 apply，否则 apply_async。

    ``on_error``：broker 不可用等派发异常时回写业务记录（避免 clone 永久 PENDING）。
    """
    from django.conf import settings
    from django.db import transaction

    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        return task.apply(args=args or [], kwargs=kwargs or {}, task_id=task_id)

    def _run() -> None:
        try:
            task.apply_async(args=args or [], kwargs=kwargs or {}, task_id=task_id)
        except Exception as exc:  # noqa: BLE001 提交后派发失败不能冒泡成业务 500
            logger.warning("dispatch task failed: %s", getattr(task, "name", task), exc_info=True)
            if on_error is not None:
                on_error(exc)

    transaction.on_commit(_run)
    return None


def _rerun_name(name: Any) -> str:
    """重跑记录名：保留 ``-rerun`` 后缀并截断到模型列上限（255）。"""
    suffix = "-rerun"
    return f"{str(name or '')[: 255 - len(suffix)]}{suffix}"


def rerun_record(user: Any, kind: str, pk: str) -> dict[str, Any]:
    """重跑记录（导出 / 导入 / 报表）：新记录 + 同链路重放（以操作者身份执行）。"""
    record = _fetch(user, kind, pk)
    if record is None:
        return {"ok": False, "detail": str(_("The task does not exist or you do not have permission to access it"))}
    if str(getattr(record, "status", "")) in ACTIVE_STATUSES:
        return {"ok": False, "detail": str(_("The task is still running; stop it before rerunning"))}
    try:
        if kind == TYPE_TASK:
            return {"ok": False, "detail": str(_("Rerun is not supported for this task type"))}
        if kind == TYPE_IMPORT:
            return _rerun_import(record, user)
        if str(record.module or "") == REPORT_MODULE:
            return _rerun_report(record, user)
        return _rerun_export(record, user)
    except Exception:  # noqa: BLE001 重跑失败归一为可读文案
        # 异常原文可能含 SQL/连接串/内部路径：只进日志，不回传任务中心
        logger.warning("rerun task failed. kind:%s pk:%s", kind, pk, exc_info=True)
        return {"ok": False, "detail": str(_("The task failed, please try again later"))}


def _rerun_export(record: Any, user: Any) -> dict[str, Any]:
    from task.models.export import ExportRecord

    view_path = resolve_view_path(record.path)
    if not view_path or not record.params:
        return {"ok": False, "detail": str(_("The original export request cannot be replayed"))}
    clone = ExportRecord.objects.create(
        name=_rerun_name(record.name),
        module=record.module,
        path=record.path,
        file_format=record.file_format,
        params=record.params,
        status=ExportRecord.Status.PENDING,
    )
    task = import_string("system.tasks.async_export_data_task")
    _dispatch(
        task,
        args=[str(clone.pk), view_path, record.params, str(getattr(user, "pk", "") or "")],
        on_error=lambda exc: ExportRecord.objects.filter(pk=clone.pk).update(status=ExportRecord.Status.FAILURE),
    )
    return {"ok": True, "detail": str(_("Rerun submitted")), "data": {"record_id": str(clone.pk)}}


def _rerun_import(record: Any, user: Any) -> dict[str, Any]:
    from task.models.import_ import ImportRecord

    view_path = resolve_view_path(record.path)
    if not view_path or not record.source_file_id:
        return {"ok": False, "detail": str(_("The original import request cannot be replayed"))}
    clone = ImportRecord.objects.create(
        name=_rerun_name(record.name),
        module=record.module,
        path=record.path,
        action=record.action,
        params=record.params,
        source_file=record.source_file,
        status=ImportRecord.Status.PENDING,
    )
    task = import_string("system.tasks.async_import_data_task")
    _dispatch(
        task,
        args=[str(clone.pk), view_path, str(getattr(user, "pk", "") or "")],
        on_error=lambda exc: ImportRecord.objects.filter(pk=clone.pk).update(status=ImportRecord.Status.FAILURE),
    )
    return {"ok": True, "detail": str(_("Rerun submitted")), "data": {"record_id": str(clone.pk)}}


def _rerun_report(record: Any, user: Any = None) -> dict[str, Any]:
    if not is_package_enabled("dataset"):
        return {"ok": False, "detail": str(_("Dataset capability is unavailable"))}
    from dataset.analysis_tasks import _precreate_record, run_scheduled_report
    from dataset.models.dataset import Report

    report_id = str((record.params or {}).get("report_id") or "")
    report = Report.objects.filter(pk=report_id).first() if report_id else None
    if report is None:
        return {"ok": False, "detail": str(_("The original report no longer exists"))}
    new_record = _precreate_record(report, creator=user)
    # 重跑与「run 动作」同为手动触发：不推进调度簿记 last_run_at（bookkeep_schedule=False），
    # last_status 照常写——否则重跑恰好落在到期点与派发扫描之间会吞掉当期投递
    _dispatch(
        run_scheduled_report, kwargs={"report_id": str(report.pk), "bookkeep_schedule": False}, task_id=new_record
    )
    return {"ok": True, "detail": str(_("Rerun submitted")), "data": {"record_id": str(new_record)}}
