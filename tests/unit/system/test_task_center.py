# -*- coding: utf-8 -*-
"""任务中心后端单测：统一视图 + 协作式取消 + 白名单重跑。

覆盖：三类记录聚合与数据域（超管全量 / 普通用户仅本人）、过滤与分页、取消的
三种状态语义（PENDING 立即终态 / RUNNING 协作点 / 已终态幂等）、取消标记与
任务安全点检查、重跑的解析与派发（重放链路用 stub 记录，不真跑任务）。
"""

import uuid

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from task.models.export import ExportRecord
from task.models.import_ import ImportRecord
from task.models.task import TaskExecution
from task.utils import task_center, task_center_unified
from task.utils.task_center import (
    TaskCancelled,
    cancel_record,
    clear_cancel,
    ensure_not_cancelled,
    is_cancel_requested,
    request_cancel,
    rerun_record,
    resolve_view_path,
    unified_rows,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_broker(monkeypatch):
    """revoke 打桩（不依赖 broker），并记录调用。"""
    calls = []
    from server.celery import app

    monkeypatch.setattr(app.control, "revoke", lambda task_id, terminate=False: calls.append(task_id))
    return calls


@pytest.fixture(autouse=True)
def _clean_records():
    ExportRecord.objects.all().delete()
    ImportRecord.objects.all().delete()
    TaskExecution.objects.all().delete()
    # 计数短缓存按用户+过滤条件键控：清库后同步清缓存，避免跨用例读到旧总数
    cache.delete_pattern("task_center_counts_*")
    yield
    ExportRecord.objects.all().delete()
    ImportRecord.objects.all().delete()
    TaskExecution.objects.all().delete()
    cache.delete_pattern("task_center_counts_*")


def _export(user, **kwargs):
    defaults = {
        "name": "用户导出",
        "module": "用户",
        "path": "/api/identity/user/export-async",
        "params": {"type": "xlsx"},
    }
    return ExportRecord.objects.create(creator=user, **{**defaults, **kwargs})


class TestUnifiedRows:
    def test_owner_scope(self, superuser, normal_user):
        _export(superuser, name="超管导出")
        _export(normal_user, name="用户导出")
        TaskExecution.objects.create(pk="1" * 32, name="system.tasks.demo", creator=normal_user)

        rows, total = unified_rows(superuser)
        assert total == 3 and {row["type"] for row in rows} == {"task", "export"}
        scoped, scoped_total = unified_rows(normal_user)
        assert scoped_total == 2
        assert all(row["creator"] == normal_user.username for row in scoped)

    def test_filters_and_pagination(self, superuser):
        for index in range(3):
            _export(
                superuser,
                name=f"批量导出{index}",
                status=ExportRecord.Status.FAILURE if index else ExportRecord.Status.SUCCESS,
            )
        rows, total = unified_rows(superuser, keyword="批量导出")
        assert total == 3
        failed, failed_total = unified_rows(superuser, status="FAILURE")
        assert failed_total == 2 and all(row["status"] == "FAILURE" for row in failed)
        page, page_total = unified_rows(superuser, page=1, size=1)
        assert page_total == 3 and len(page) == 1
        assert unified_rows(superuser, types=["task"])[1] == 0

    def test_counts_cached_between_requests(self, superuser):
        """首屏重复打开不重复全量 COUNT：同用户同过滤条件的计数走 10s 缓存。"""
        _export(superuser)
        unified_rows(superuser)
        with CaptureQueriesContext(connection) as ctx:
            _, total = unified_rows(superuser)
        assert total == 1
        count_queries = [q["sql"] for q in ctx.captured_queries if "COUNT(" in q["sql"].upper()]
        assert count_queries == []

    def test_rows_expose_actions_and_flags(self, superuser):
        running = _export(superuser, name="运行中", status=ExportRecord.Status.RUNNING, progress=30)
        done = _export(superuser, name="已完成", status=ExportRecord.Status.SUCCESS, progress=100)
        rows = {row["name"]: row for row in unified_rows(superuser)[0]}
        assert rows["运行中"]["can_cancel"] is True and rows["运行中"]["can_rerun"] is False
        assert rows["运行中"]["progress"] == 30
        assert rows["已完成"]["can_cancel"] is False and rows["已完成"]["can_rerun"] is True
        assert rows["已完成"]["created_time"] and rows["已完成"]["finished_time"]
        assert str(running.pk) in {row["pk"] for row in rows.values()}
        assert str(done.pk) in {row["pk"] for row in rows.values()}

    def test_import_row_progress_and_counts(self, superuser):
        record = ImportRecord.objects.create(
            creator=superuser,
            name="用户导入",
            module="用户",
            path="/api/identity/user/import-data",
            action=ImportRecord.Action.CREATE,
            status=ImportRecord.Status.SUCCESS,
            progress=100,
            total=10,
            success_rows=9,
            failed_rows=1,
        )
        row = unified_rows(superuser, types=["import"])[0][0]
        assert row["type"] == "import" and row["total"] == 10 and row["failed_rows"] == 1
        assert str(record.pk) == row["pk"]

    def test_task_rows_exclude_product_backed_executions(self, superuser):
        """导出/导入记录投递时补建的执行行由产物行承载：统一视图按 pk 排除，一件事只显示一行。"""
        record = _export(superuser, name="报表导出")
        # 同一 pk 的执行历史（pk = celery task_id 契约，after_task_publish 自动补建）
        TaskExecution.objects.create(pk=record.pk, name="system.tasks.run_report", creator=superuser)
        standalone = TaskExecution.objects.create(pk="2" * 32, name="system.tasks.cleanup", creator=superuser)

        rows, total = unified_rows(superuser)
        assert [row["pk"] for row in rows].count(str(record.pk)) == 1  # 只以产物行出现一次
        assert total == 2  # 1 条产物行 + 1 条独立执行行

        task_rows, task_total = unified_rows(superuser, types=["task"])
        assert task_total == 1 and len(task_rows) == 1
        # 断言按名称（pk 形态：32 位字符串主键入库后按带连字符 UUID 输出）
        assert task_rows[0]["name"] == standalone.name

    def test_creator_and_time_range_filters(self, superuser, normal_user):
        """触发人按用户名模糊匹配；时间范围过滤沿用 created_time 口径。"""
        _export(superuser, name="超管导出")
        _export(normal_user, name="用户导出")
        TaskExecution.objects.create(pk="3" * 32, name="system.tasks.demo", creator=normal_user)

        rows, total = unified_rows(superuser, creator=normal_user.username)
        assert total == 2 and all(row["creator"] == normal_user.username for row in rows)

        future = timezone.now() + timezone.timedelta(days=1)
        past = timezone.now() - timezone.timedelta(days=1)
        assert unified_rows(superuser, start=future)[1] == 0
        assert unified_rows(superuser, end=past)[1] == 0
        assert unified_rows(superuser, start=past, end=future)[1] == 3

    def test_task_row_exposes_cost_and_periodic_task(self, superuser):
        """执行行补齐耗时与所属定时任务，并标记可在任务中心清理。"""
        from django_celery_beat.models import CrontabSchedule, PeriodicTask

        schedule = CrontabSchedule.objects.create(
            minute="1", hour="2", day_of_week="*", day_of_month="*", month_of_year="*"
        )
        periodic = PeriodicTask.objects.create(
            name="每日清理", task="system.tasks.auto_clean_operation_job", crontab=schedule
        )
        finished = timezone.now()
        TaskExecution.objects.create(
            pk="4" * 32,
            name="system.tasks.auto_clean_operation_job",
            periodic_task=periodic,
            creator=superuser,
            status=TaskExecution.Status.SUCCESS,
            date_start=finished - timezone.timedelta(seconds=5),
            date_finished=finished,
        )

        row = unified_rows(superuser, types=["task"])[0][0]
        assert row["periodic_task"] == "每日清理"
        assert row["time_cost"] == 5.0
        assert row["can_delete"] is True
        assert row["module"] == ""


class TestCancel:
    def test_pending_cancelled_immediately(self, superuser, _no_broker):
        record = _export(superuser, status=ExportRecord.Status.PENDING)
        result = cancel_record(superuser, "export", str(record.pk))
        record.refresh_from_db()
        assert result["ok"] is True and record.status == ExportRecord.Status.REVOKED
        assert _no_broker == [str(record.pk)]

    def test_pending_cancelled_marks_unified_execution_revoked(self, superuser, _no_broker):
        """取消 PENDING 记录时同 pk 的执行记录同步收口，避免健康度长期算作待执行。"""
        record = _export(superuser, status=ExportRecord.Status.PENDING)
        TaskExecution.objects.create(pk=record.pk, name="x.tasks.pending", creator=superuser)

        cancel_record(superuser, "export", str(record.pk))

        execution = TaskExecution.objects.get(pk=record.pk)
        assert execution.status == TaskExecution.Status.REVOKED
        assert execution.date_finished is not None

    def test_pending_report_cancel_releases_dispatch_claim(self, superuser, _no_broker):
        """取消待执行的定时报表时立即释放派发占位（执行体不会运行，finally 不会释放）。"""
        from dataset.analysis_tasks import report_dispatch_claim_key

        report_id = str(uuid.uuid4())
        cache.set(report_dispatch_claim_key(report_id), "1", 60)
        record = _export(
            superuser,
            module="Report",
            params={"report_id": report_id},
            status=ExportRecord.Status.PENDING,
        )

        cancel_record(superuser, "export", str(record.pk))

        assert cache.get(report_dispatch_claim_key(report_id)) is None

    def test_running_requests_cooperative_stop(self, superuser, _no_broker):
        record = _export(superuser, status=ExportRecord.Status.RUNNING)
        result = cancel_record(superuser, "export", str(record.pk))
        record.refresh_from_db()
        assert result["ok"] is True
        assert record.status == ExportRecord.Status.RUNNING  # 协作式：任务在安全点收敛
        assert is_cancel_requested(record.pk) is True
        clear_cancel(record.pk)

    def test_finished_task_idempotent(self, superuser):
        record = _export(superuser, status=ExportRecord.Status.SUCCESS)
        assert cancel_record(superuser, "export", str(record.pk))["ok"] is True

    def test_foreign_record_invisible(self, superuser, normal_user):
        record = _export(superuser)
        assert cancel_record(normal_user, "export", str(record.pk))["ok"] is False

    def test_unknown_kind(self, superuser):
        assert cancel_record(superuser, "unknown", "x")["ok"] is False

    def test_safety_point_raises(self):
        request_cancel("safety-point-1")
        with pytest.raises(TaskCancelled):
            ensure_not_cancelled("safety-point-1")
        clear_cancel("safety-point-1")
        ensure_not_cancelled("safety-point-1")


class TestRerun:
    def test_resolve_view_path(self):
        assert resolve_view_path("/api/identity/user/export-async").endswith("UserViewSet")
        assert resolve_view_path("/no/such/path") == ""
        assert resolve_view_path("") == ""

    def test_export_rerun_clones_and_dispatches(self, superuser, monkeypatch):
        dispatched = []
        # 重跑派发实现位于 task_center_unified（task_center 仅再导出），patch 须与实现同源
        monkeypatch.setattr(
            task_center_unified,
            "_dispatch",
            lambda task, args=None, kwargs=None, task_id=None, on_error=None: dispatched.append(args),
        )
        record = _export(superuser, status=ExportRecord.Status.SUCCESS)
        result = rerun_record(superuser, "export", str(record.pk))
        assert result["ok"] is True
        clone = ExportRecord.objects.exclude(pk=record.pk).get()
        assert clone.status == ExportRecord.Status.PENDING and clone.params == record.params
        assert dispatched and dispatched[0][0] == str(clone.pk)
        assert dispatched[0][1].endswith("UserViewSet")

    def test_import_rerun_requires_source_file(self, superuser):
        record = ImportRecord.objects.create(
            creator=superuser,
            name="导入",
            module="用户",
            path="/api/identity/user/import-data",
            action=ImportRecord.Action.CREATE,
            status=ImportRecord.Status.FAILURE,
        )
        result = rerun_record(superuser, "import", str(record.pk))
        assert result["ok"] is False  # 缺源文件 → 不可重放

    def test_running_record_not_rerunnable(self, superuser):
        record = _export(superuser, status=ExportRecord.Status.RUNNING)
        assert rerun_record(superuser, "export", str(record.pk))["ok"] is False

    def test_rerun_error_detail_hides_internal_text(self, superuser, monkeypatch):
        """重跑异常原文只进日志：任务中心拿到统一可读文案，不泄露 SQL/路径/连接串。"""
        record = _export(superuser, status=ExportRecord.Status.SUCCESS)
        monkeypatch.setattr(
            task_center_unified,
            "_rerun_export",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("internal-marker /tmp/secret.sql")),
        )
        result = rerun_record(superuser, "export", str(record.pk))
        assert result["ok"] is False
        assert "internal-marker" not in result["detail"]
        assert "/tmp/secret.sql" not in result["detail"]

    def test_task_execution_rerun_unsupported(self, superuser):
        TaskExecution.objects.create(pk="2" * 32, name="system.tasks.demo", creator=superuser)
        assert rerun_record(superuser, "task", "2" * 32)["ok"] is False

    def test_report_rerun_without_report(self, superuser):
        record = _export(
            superuser,
            name="报表-20260922",
            module="Report",
            params={"report_id": "00000000-0000-0000-0000-000000000000"},
            status=ExportRecord.Status.SUCCESS,
        )
        result = rerun_record(superuser, "export", str(record.pk))
        assert result["ok"] is False

    def test_report_rerun_dispatches_without_schedule_bookkeeping(self, superuser, monkeypatch):
        """报表重跑属手动触发：派发 kwargs 携带 bookkeep_schedule=False（不推进 last_run_at）。"""
        from dataset.analysis_tasks import run_scheduled_report
        from dataset.models.dataset import Dataset, Report

        dispatched = []
        monkeypatch.setattr(
            task_center_unified,
            "_dispatch",
            lambda task, args=None, kwargs=None, task_id=None: dispatched.append((task, kwargs, task_id)),
        )
        dataset = Dataset.objects.create(name="重跑数据集", bound_model="identity.userinfo", creator=superuser)
        report = Report.objects.create(name="重跑报表-调度簿记", dataset=dataset, creator=superuser)
        record = _export(
            superuser,
            name="报表-重跑",
            module="Report",
            params={"report_id": str(report.pk)},
            status=ExportRecord.Status.SUCCESS,
        )
        result = rerun_record(superuser, "export", str(record.pk))
        assert result["ok"] is True
        task, kwargs, task_id = dispatched[0]
        assert task is run_scheduled_report
        assert kwargs == {"report_id": str(report.pk), "bookkeep_schedule": False}
        clone = ExportRecord.objects.exclude(pk=record.pk).get()
        assert task_id == str(clone.pk)

    def test_foreign_record_not_rerunnable(self, superuser, normal_user):
        record = _export(superuser, status=ExportRecord.Status.SUCCESS)
        assert rerun_record(normal_user, "export", str(record.pk))["ok"] is False


class TestExecutionRevokeMarking:
    def test_mark_execution_revoked_sets_terminal(self, superuser):
        TaskExecution.objects.create(pk="3" * 32, name="system.tasks.demo", creator=superuser, status="RUNNING")
        task_center.mark_execution_revoked("3" * 32)
        row = TaskExecution.objects.get(pk="3" * 32)
        assert row.status == "REVOKED" and row.date_finished is not None
        assert row.date_finished <= timezone.now()
