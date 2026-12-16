# -*- coding: utf-8 -*-
"""审批统计端点的重复 SQL 收敛：逐指标 COUNT 合并为一条条件聚合。

改前每个指标各发一条 COUNT（固定次数的重复 SQL，门禁按端点登记豁免）；
合并后统计本身只发一条聚合查询，指标集合变化不再放大查询数。数值口径与
改前逐条 COUNT 完全一致——下方用例同时断言结果，避免「查询数降了、数算错了」。
"""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from approval.models.approval import ApprovalFlow, ApprovalInstance, ApprovalNodeTask, ApprovalRequest
from approval.models.leave import Leave
from approval.services.approval import approval_stats
from approval.services.approval_flow import instance_stats
from approval.utils.leave import leave_stats
from identity.models import UserInfo

pytestmark = pytest.mark.django_db


@pytest.fixture
def applicant(db):
    return UserInfo.objects.create_user(username="stats_applicant", password="Test@123456", nickname="申请人")


@pytest.fixture
def approver(db):
    return UserInfo.objects.create_user(username="stats_approver", password="Test@123456", nickname="审批人")


def _count_sql(ctx, table):
    """该表的计数语句（COUNT(*) 或 COUNT(...) FILTER (WHERE ...)）。"""
    return [q["sql"] for q in ctx.captured_queries if f'FROM "{table}"' in q["sql"] and "count(" in q["sql"].lower()]


def _aggregate_sql(ctx, table):
    """该表的条件聚合语句（COUNT FILTER）：统计指标合并后的形态。"""
    return [sql for sql in _count_sql(ctx, table) if " filter (where" in sql.lower()]


def _make_leave(creator, status):
    today = timezone.localdate()
    return Leave.objects.create(
        leave_type=Leave.LeaveType.ANNUAL,
        start_date=today,
        end_date=today + datetime.timedelta(days=1),
        days="2.0",
        reason=f"stats-{status}",
        status=status,
        creator=creator,
        modifier=creator,
    )


class TestLeaveStatsQueries:
    def test_four_metrics_in_one_aggregate(self, applicant):
        """提交 / 审批中 / 已通过 / 已驳回 四个指标由一条聚合查询产出。"""
        for status in (
            Leave.Status.DRAFT,
            Leave.Status.PENDING,
            Leave.Status.APPROVED,
            Leave.Status.REJECTED,
            Leave.Status.CANCELLED,
        ):
            _make_leave(applicant, status)

        with CaptureQueriesContext(connection) as ctx:
            data = leave_stats(applicant, days=30)

        assert len(_count_sql(ctx, "approval_leave")) == 1, _count_sql(ctx, "approval_leave")
        assert data == {"days": 30, "submitted": 5, "pending": 1, "approved": 1, "rejected": 1}


class TestInstanceStatsQueries:
    def test_acted_metrics_in_one_aggregate(self, applicant, approver):
        """「我通过 / 我驳回」由节点任务表的一条条件聚合产出，提交数仍是实例表单条计数。"""
        flow = ApprovalFlow.objects.create(name="统计流程", code="stats_flow")
        ApprovalInstance.objects.create(flow=flow, flow_name=flow.name, title="统计实例", creator=applicant)
        acted_at = timezone.now() - datetime.timedelta(minutes=5)
        for status in (
            ApprovalNodeTask.Status.APPROVED,
            ApprovalNodeTask.Status.REJECTED,
            ApprovalNodeTask.Status.CANCELLED,
        ):
            ApprovalNodeTask.objects.create(
                instance=ApprovalInstance.objects.filter(creator=applicant).first(),
                node_name="统计节点",
                assignee=approver,
                actor=approver,
                status=status,
                acted_at=acted_at,
            )

        with CaptureQueriesContext(connection) as ctx:
            data = instance_stats(approver, days=30)

        assert len(_aggregate_sql(ctx, "approval_approvalnodetask")) == 1, _count_sql(ctx, "approval_approvalnodetask")
        # 第二条是同表的待办计数（pending_count_for，10s 短缓存；缓存未命中才发）
        assert len(_count_sql(ctx, "approval_approvalnodetask")) == 2, _count_sql(ctx, "approval_approvalnodetask")
        assert data["days"] == 30
        assert data["approved"] == 1
        assert data["rejected"] == 1
        assert data["submitted"] == 0  # 审批人未发起
        assert isinstance(data["pending"], int)


class TestApprovalStatsQueries:
    def test_three_metrics_in_one_aggregate(self, applicant, approver):
        """提交 / 通过 / 驳回 三个指标由一条条件聚合产出，数值与逐条 COUNT 口径一致。"""
        approved_at = timezone.now()
        for status in (ApprovalRequest.Status.APPROVED, ApprovalRequest.Status.REJECTED):
            ApprovalRequest.objects.create(
                module="User",
                method="DELETE",
                path=f"/api/identity/user/{status.lower()}",
                status=status,
                creator=applicant,
                approver=approver,
                approved_at=approved_at,
            )
        ApprovalRequest.objects.create(
            module="User", method="DELETE", path="/api/identity/user/mine", creator=applicant
        )

        with CaptureQueriesContext(connection) as ctx:
            data = approval_stats(approver, days=30)

        # 指标合并后只剩一条条件聚合；另两条必要查询是审批时长明细与待办计数
        assert len(_aggregate_sql(ctx, "approval_approvalrequest")) == 1, _count_sql(ctx, "approval_approvalrequest")
        assert len(_count_sql(ctx, "approval_approvalrequest")) == 2, _count_sql(ctx, "approval_approvalrequest")
        assert data["submitted"] == 0  # 审批人未发起
        assert data["approved"] == 1
        assert data["rejected"] == 1
        assert data["avg_approval_seconds"] is not None
        assert isinstance(data["pending"], int)
