# -*- coding: utf-8 -*-
"""审批流增强：依次会签 / 发起人自选审批人 / 并行网关 / 表单控件与字典联动。"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from approval.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalInstance, ApprovalNodeTask
from approval.serializers.approval_flow import ApprovalFlowSerializer
from approval.services.approval_flow import (
    approve_task,
    create_instance,
    reject_task,
    resolve_assignee_pairs,
    return_instance,
    returnable_nodes,
    validate_form,
)
from identity.models import UserInfo
from system.models.dict import DataDict

pytestmark = pytest.mark.django_db


@pytest.fixture
def applicant(db):
    return UserInfo.objects.create_user(username="adv_applicant", password="Test@123456", nickname="申请人")


@pytest.fixture
def users(db):
    rows = {}
    for name in ("adv_a", "adv_b", "adv_c", "adv_d"):
        rows[name] = UserInfo.objects.create_user(username=name, password="Test@123456", nickname=name.upper())
    return rows


def make_flow(code, nodes, form_schema=None):
    flow = ApprovalFlow.objects.create(name=f"流程-{code}", code=code, form_schema=form_schema or [], is_active=True)
    for index, node in enumerate(nodes):
        ApprovalFlowNode.objects.create(
            flow=flow,
            name=node.get("name") or f"节点{index + 1}",
            order=node.get("order") or index + 1,
            node_type=node.get("node_type") or ApprovalFlowNode.NodeType.APPROVAL,
            approve_type=node.get("approve_type") or ApprovalFlowNode.ApproveType.OR,
            approve_ratio=node.get("approve_ratio", 100),
            assignee_type=node.get("assignee_type") or ApprovalFlowNode.AssigneeType.USER,
            assignee_value=node.get("assignee_value", ""),
            condition=node.get("condition") or {},
            routes=node.get("routes") or [],
            layout={},
            timeout_hours=0,
        )
    return flow


class TestSequentialApprove:
    def test_seq_spawns_next_candidate_one_by_one(self, applicant, users):
        flow = make_flow(
            "seq_flow",
            [
                {
                    "name": "依次审批",
                    "approve_type": ApprovalFlowNode.ApproveType.SEQ,
                    "assignee_value": "adv_b,adv_a",
                }
            ],
        )
        instance, error = create_instance(flow=flow, applicant=applicant, title="依次", form_data={})
        assert error is None
        # 首人为配置顺序中的 adv_b
        first = ApprovalNodeTask.objects.get(instance=instance)
        assert first.assignee_id == users["adv_b"].pk
        assert first.sequence == 0

        ok, _ = approve_task(first.pk, users["adv_b"])
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.PENDING
        second = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        assert second.assignee_id == users["adv_a"].pk
        assert second.sequence == 1

        ok, _ = approve_task(second.pk, users["adv_a"])
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED

    def test_seq_transfer_keeps_sequence(self, applicant, users):
        from approval.services.approval_flow import transfer_task

        flow = make_flow(
            "seq_transfer",
            [
                {
                    "name": "依次审批",
                    "approve_type": ApprovalFlowNode.ApproveType.SEQ,
                    "assignee_value": "adv_a,adv_b",
                }
            ],
        )
        instance, _ = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        first = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        ok, _ = transfer_task(first.pk, users["adv_a"], "adv_c")
        assert ok
        transferred = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        assert transferred.assignee_id == users["adv_c"].pk
        assert transferred.sequence == 0
        ok, _ = approve_task(transferred.pk, users["adv_c"])
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.PENDING
        second = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        assert second.assignee_id == users["adv_b"].pk


class TestSelectedAssignee:
    def test_select_requires_selection(self, applicant, users):
        flow = make_flow(
            "select_flow",
            [{"name": "自选审批", "assignee_type": ApprovalFlowNode.AssigneeType.SELECT}],
        )
        instance, error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        assert instance is None
        assert "select" in str(error).lower() or "选择" in str(error)

    def test_select_snapshot_and_pool(self, applicant, users):
        flow = make_flow(
            "select_pool",
            [
                {
                    "name": "自选审批",
                    "assignee_type": ApprovalFlowNode.AssigneeType.SELECT,
                    "assignee_value": "adv_a,adv_b",
                }
            ],
        )
        _instance, error = create_instance(
            flow=flow,
            applicant=applicant,
            title="x",
            form_data={},
            node_assignees={"1": ["adv_c"]},
        )
        assert error  # 池外用户

        instance, error = create_instance(
            flow=flow,
            applicant=applicant,
            title="x",
            form_data={},
            node_assignees={"1": ["adv_a"]},
        )
        assert error is None
        assert instance.node_assignees == {"1": ["adv_a"]}
        task = ApprovalNodeTask.objects.get(instance=instance)
        assert task.assignee_id == users["adv_a"].pk

    def test_select_assignee_pairs_order(self, applicant, users):
        node = ApprovalFlowNode(
            order=1,
            name="自选",
            node_type=ApprovalFlowNode.NodeType.APPROVAL,
            assignee_type=ApprovalFlowNode.AssigneeType.SELECT,
            assignee_value="",
        )
        pairs = resolve_assignee_pairs(node, applicant, {}, {"1": ["adv_b", "adv_a"]})
        assert [user.username for user, _source in pairs] == ["adv_b", "adv_a"]


class TestParallelGateway:
    def _flow(self, code="parallel_flow"):
        return make_flow(
            code,
            [
                {
                    "order": 1,
                    "name": "并行网关",
                    "node_type": ApprovalFlowNode.NodeType.FORK,
                    "routes": [{"target": 2}, {"target": 3}],
                },
                {"order": 2, "name": "分支A", "assignee_value": "adv_a"},
                {"order": 3, "name": "分支B", "assignee_value": "adv_b"},
                {"order": 4, "name": "汇聚", "node_type": ApprovalFlowNode.NodeType.JOIN},
                {"order": 5, "name": "汇聚后", "assignee_value": "adv_c"},
            ],
        )

    def test_parallel_join(self, applicant, users):
        flow = self._flow()
        instance, error = create_instance(flow=flow, applicant=applicant, title="并行", form_data={})
        assert error is None
        tasks = ApprovalNodeTask.objects.filter(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        assert {task.node_name for task in tasks} == {"分支A", "分支B"}
        assert {task.branch_key for task in tasks} == {"1:0", "1:1"}
        join = flow.nodes.get(order=4)
        instance.refresh_from_db()
        assert instance.current_node_id == join.pk

        task_a = tasks.get(node_name="分支A")
        ok, _ = approve_task(task_a.pk, users["adv_a"])
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.PENDING
        assert instance.current_node_id == join.pk

        task_b = ApprovalNodeTask.objects.get(instance=instance, node_name="分支B")
        ok, _ = approve_task(task_b.pk, users["adv_b"])
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.PENDING
        assert instance.current_node_id == flow.nodes.get(order=5).pk
        assert instance.branch_state["1"]["done"] == ["1:0", "1:1"]

        task_c = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        ok, _ = approve_task(task_c.pk, users["adv_c"])
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED

    def test_parallel_branch_reject_terminates(self, applicant, users):
        flow = self._flow("parallel_reject")
        instance, _ = create_instance(flow=flow, applicant=applicant, title="并行", form_data={})
        task = ApprovalNodeTask.objects.get(instance=instance, node_name="分支A")
        ok, _ = reject_task(task.pk, users["adv_a"], "不同意")
        assert ok
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.REJECTED
        assert not ApprovalNodeTask.objects.filter(instance=instance, status=ApprovalNodeTask.Status.PENDING).exists()

    def test_return_blocked_in_parallel(self, applicant, users):
        flow = self._flow("parallel_return")
        instance, _ = create_instance(flow=flow, applicant=applicant, title="并行", form_data={})
        task = ApprovalNodeTask.objects.get(instance=instance, node_name="分支A")
        ok, detail = return_instance(instance, users["adv_a"], "退回", task_pk=task.pk)
        assert not ok
        assert "parallel" in str(detail).lower() or "并行" in str(detail)


class TestFormWidgets:
    def test_dict_option_validation(self, applicant):
        parent = DataDict.objects.create(code="flow_test_kind", label="类型", is_active=True)
        DataDict.objects.create(parent=parent, code="a", label="A", value="a", is_active=True)
        DataDict.objects.create(parent=parent, code="b", label="B", value="b", is_active=True)
        flow = make_flow(
            "dict_flow",
            [{"name": "审批", "assignee_value": "adv_a"}],
            form_schema=[{"key": "kind", "label": "类型", "type": "radio", "dict": "flow_test_kind"}],
        )
        assert validate_form(flow, {"kind": "a"}) is None
        assert validate_form(flow, {"kind": "z"}) is not None

    def test_widget_validations(self, applicant):
        flow = make_flow(
            "widget_flow",
            [{"name": "审批", "assignee_value": "adv_a"}],
            form_schema=[
                {"key": "when", "label": "日期", "type": "date"},
                {"key": "range", "label": "区间", "type": "daterange"},
                {"key": "files", "label": "附件", "type": "upload"},
                {"key": "tags", "label": "多选", "type": "checkbox", "options": ["x", "y"]},
                {"key": "on", "label": "开关", "type": "switch"},
                {
                    "key": "rows",
                    "label": "明细",
                    "type": "table",
                    "columns": [
                        {"key": "name", "label": "名称", "type": "text"},
                        {"key": "qty", "label": "数量", "type": "number"},
                    ],
                },
            ],
        )
        good = {
            "when": "2026-12-01",
            "range": ["2026-12-01", "2026-12-31"],
            "files": ["1", "2"],
            "tags": ["x"],
            "on": True,
            "rows": [{"name": "a", "qty": 2}],
        }
        assert validate_form(flow, good) is None
        assert validate_form(flow, {**good, "when": "2026-13-01"}) is not None
        assert validate_form(flow, {**good, "range": ["2026-12-31", "2026-12-01"]}) is not None
        assert validate_form(flow, {**good, "tags": ["z"]}) is not None
        assert validate_form(flow, {**good, "rows": [{"qty": "纳"}]}) is not None

    def test_user_widget_validation(self, applicant, users):
        flow = make_flow(
            "user_flow",
            [{"name": "审批", "assignee_value": "adv_a"}],
            form_schema=[{"key": "owner", "label": "负责人", "type": "user", "multiple": False}],
        )
        assert validate_form(flow, {"owner": "adv_b"}) is None
        assert validate_form(flow, {"owner": "missing_user"}) is not None

    def test_user_widget_validates_by_pk_in_single_query(self, applicant, users):
        """用户名 / 主键两种引用形态共用同一结果集：一次校验只查一次库。"""
        flow = make_flow(
            "user_flow_pk",
            [{"name": "审批", "assignee_value": "adv_a"}],
            form_schema=[{"key": "owner", "label": "负责人", "type": "user", "multiple": False}],
        )
        with CaptureQueriesContext(connection) as captured:
            assert validate_form(flow, {"owner": str(users["adv_b"].pk)}) is None
        assert len(captured.captured_queries) == 1

        with CaptureQueriesContext(connection) as captured:
            assert validate_form(flow, {"owner": "missing_user"}) is not None
        assert len(captured.captured_queries) == 1


class TestSerializerValidation:
    def _payload(self, nodes, form_schema=None):
        return {
            "name": "流程",
            "code": "serializer_flow",
            "is_active": True,
            "form_schema": form_schema or [],
            "nodes": nodes,
        }

    def test_fork_requires_join(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [
                    {"name": "网关", "order": 1, "node_type": "fork", "routes": [{"target": 2}, {"target": 3}]},
                    {"name": "A", "order": 2, "assignee_type": "user", "assignee_value": "a"},
                    {"name": "B", "order": 3, "assignee_type": "user", "assignee_value": "b"},
                ]
            )
        )
        assert not serializer.is_valid()
        assert "join" in str(serializer.errors).lower() or "汇聚" in str(serializer.errors)

    def test_fork_requires_two_branches(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [
                    {"name": "网关", "order": 1, "node_type": "fork", "routes": [{"target": 2}]},
                    {"name": "A", "order": 2, "assignee_type": "user", "assignee_value": "a"},
                    {"name": "汇聚", "order": 3, "node_type": "join"},
                ]
            )
        )
        assert not serializer.is_valid()

    def test_duplicate_join_rejected(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [
                    {"name": "网关1", "order": 1, "node_type": "fork", "routes": [{"target": 2}, {"target": 3}]},
                    {"name": "A", "order": 2, "assignee_type": "user", "assignee_value": "a"},
                    {"name": "B", "order": 3, "assignee_type": "user", "assignee_value": "b"},
                    {"name": "汇聚", "order": 4, "node_type": "join"},
                    {"name": "网关2", "order": 5, "node_type": "fork", "routes": [{"target": 6}, {"target": 7}]},
                    {"name": "C", "order": 6, "assignee_type": "user", "assignee_value": "c"},
                    {"name": "D", "order": 7, "assignee_type": "user", "assignee_value": "d"},
                ]
            )
        )
        assert not serializer.is_valid()

    def test_form_schema_dict_conflict(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [{"name": "A", "order": 1, "assignee_type": "user", "assignee_value": "a"}],
                form_schema=[{"key": "kind", "label": "类型", "type": "select", "dict": "x_dict", "options": ["a"]}],
            )
        )
        assert not serializer.is_valid()

    def test_form_schema_table_columns(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [{"name": "A", "order": 1, "assignee_type": "user", "assignee_value": "a"}],
                form_schema=[{"key": "rows", "label": "明细", "type": "table", "columns": []}],
            )
        )
        assert not serializer.is_valid()

    def test_seq_node_accepts_select_assignee(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [
                    {
                        "name": "依次",
                        "order": 1,
                        "node_type": "approval",
                        "approve_type": "SEQ",
                        "assignee_type": "select",
                        "assignee_value": "",
                    }
                ]
            )
        )
        assert serializer.is_valid(), serializer.errors

    def test_join_with_condition_rejected(self):
        serializer = ApprovalFlowSerializer(
            data=self._payload(
                [
                    {"name": "网关", "order": 1, "node_type": "fork", "routes": [{"target": 2}, {"target": 3}]},
                    {"name": "A", "order": 2, "assignee_type": "user", "assignee_value": "a"},
                    {"name": "B", "order": 3, "assignee_type": "user", "assignee_value": "b"},
                    {
                        "name": "汇聚",
                        "order": 4,
                        "node_type": "join",
                        "condition": {"field": "amount", "op": "gte", "value": 1},
                    },
                ]
            )
        )
        assert not serializer.is_valid()


class TestParallelReturnRestriction:
    def _flow(self, code):
        return make_flow(
            code,
            [
                {"order": 1, "name": "起点", "assignee_value": "adv_d"},
                {
                    "order": 2,
                    "name": "并行网关",
                    "node_type": ApprovalFlowNode.NodeType.FORK,
                    "routes": [{"target": 3}, {"target": 4}],
                },
                {"order": 3, "name": "分支A", "assignee_value": "adv_a"},
                {"order": 4, "name": "分支B", "assignee_value": "adv_b"},
                {"order": 5, "name": "汇聚", "node_type": ApprovalFlowNode.NodeType.JOIN},
                {"order": 6, "name": "汇聚后", "assignee_value": "adv_c"},
            ],
        )

    def _advance_to_post_join(self, instance, users):
        task_start = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        assert approve_task(task_start.pk, users["adv_d"])[0]
        for name in ("分支A", "分支B"):
            task = ApprovalNodeTask.objects.get(
                instance=instance, node_name=name, status=ApprovalNodeTask.Status.PENDING
            )
            assert approve_task(task.pk, users[{"分支A": "adv_a", "分支B": "adv_b"}[name]])[0]
        instance.refresh_from_db()
        assert instance.current_node.name == "汇聚后"

    def test_return_target_inside_span_rejected(self, applicant, users):
        flow = self._flow("parallel_return_span")
        instance, error = create_instance(flow=flow, applicant=applicant, title="并行", form_data={})
        assert error is None
        self._advance_to_post_join(instance, users)

        # 并行分支节点不作为可退回目标（fork 之前的节点仍可退回）
        orders = [row["order"] for row in returnable_nodes(instance)]
        assert orders == [1]
        task = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        ok, detail = return_instance(instance, users["adv_c"], "退到分支", target_order=3, task_pk=task.pk)
        assert not ok
        assert "parallel" in str(detail).lower() or "并行" in str(detail)

    def test_return_to_pre_fork_node_allowed(self, applicant, users):
        flow = self._flow("parallel_return_outside")
        instance, _ = create_instance(flow=flow, applicant=applicant, title="并行", form_data={})
        self._advance_to_post_join(instance, users)

        orders = [row["order"] for row in returnable_nodes(instance)]
        assert orders == [1]
        task = ApprovalNodeTask.objects.get(instance=instance, status=ApprovalNodeTask.Status.PENDING)
        ok, detail = return_instance(instance, users["adv_c"], "退到起点", target_order=1, task_pk=task.pk)
        assert ok, detail
        instance.refresh_from_db()
        assert instance.current_node_id == flow.nodes.get(order=1).pk


class TestUploadOwnership:
    def test_upload_ownership_checked_with_user(self, applicant):
        flow = make_flow(
            "upload_flow",
            [{"name": "审批", "assignee_value": "adv_a"}],
            form_schema=[{"key": "files", "label": "附件", "type": "upload"}],
        )
        # 无用户上下文（种子 / 脚本）：只校验结构
        assert validate_form(flow, {"files": ["999999999"]}) is None
        # 有用户上下文：不存在 / 非本人上传的文件 fail-closed
        assert validate_form(flow, {"files": ["999999999"]}, applicant) is not None
        assert validate_form(flow, {"files": [{"pk": "999999999", "filename": "x.pdf"}]}, applicant) is not None
