# -*- coding: utf-8 -*-
"""全量审批流引擎一期 API 集成：流程定义 CRUD + 流程审批中心主链路 + 菜单权限。"""

import uuid

import pytest
from django.db.models import Q

from approval.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalInstance, ApprovalNodeTask
from identity.models import UserInfo
from system.models import Menu

pytestmark = pytest.mark.django_db

FLOWS_URL = "/api/approval/approval-flows"
INSTANCES_URL = "/api/approval/approval-instances"


def make_flow(code="leave_api", nodes=None, form_schema=None, is_active=True):
    flow = ApprovalFlow.objects.create(
        name=f"流程-{code}", code=code, form_schema=form_schema or [], is_active=is_active
    )
    for index, node in enumerate(nodes or [{"name": "初审"}]):
        ApprovalFlowNode.objects.create(
            flow=flow,
            name=node.get("name") or f"节点{index + 1}",
            order=node.get("order") or index + 1,
            approve_type=node.get("approve_type") or ApprovalFlowNode.ApproveType.OR,
            assignee_type=node.get("assignee_type") or ApprovalFlowNode.AssigneeType.USER,
            assignee_value=node.get("assignee_value", "flow_approver"),
            condition=node.get("condition") or {},
            timeout_hours=node.get("timeout_hours") or 0,
        )
    return flow


@pytest.fixture
def approver(db):
    return UserInfo.objects.create_superuser(
        username="flow_approver", email="approver@example.com", password="Test@123456", nickname="审批人"
    )


@pytest.fixture
def approver_role(approver):
    """占位：审批人 fixture 为超管（见 TestApprovalInstanceApi 说明）。"""
    return None


def grant(role, menu_factory, name, path, method):
    """授权菜单权限点：同名复用（menu.name 全局唯一，申请人/审批人 fixture 会授权同一权限码）。"""
    perm = Menu.objects.filter(name=name).first() or menu_factory(name, path=path, method=method)
    role.menu.add(perm)
    return perm


class TestApprovalFlowCrud:
    def test_flow_crud_with_nodes(self, auth_client):
        payload = {
            "name": "请假流程",
            "code": "leave_crud",
            "form_schema": [{"key": "days", "label": "天数", "type": "number", "required": True}],
            "nodes": [
                {"name": "初审", "assignee_type": "user", "assignee_value": "u1"},
                {"name": "终审", "order": 2, "assignee_type": "user", "assignee_value": "u2", "approve_type": "AND"},
            ],
        }
        created = auth_client.post(FLOWS_URL, payload, format="json")
        assert created.data["code"] == 1000
        flow_pk = created.data["data"]["pk"]
        assert created.data["data"]["node_count"] == 2

        listed = auth_client.get(FLOWS_URL, {"code": "leave_crud"})
        assert listed.data["data"]["total"] == 1
        row = listed.data["data"]["results"][0]
        # 列表裁剪 nodes/form_schema（只渲染 table_fields；编辑走 retrieve 取全量）
        assert "nodes" not in row and "form_schema" not in row
        assert row["node_count"] == 2
        detail = auth_client.get(f"{FLOWS_URL}/{flow_pk}")
        assert [node["name"] for node in detail.data["data"]["nodes"]] == ["初审", "终审"]
        assert detail.data["data"]["form_schema"][0]["key"] == "days"

        # 节点整体替换式更新
        updated = auth_client.patch(
            f"{FLOWS_URL}/{flow_pk}",
            {"nodes": [{"name": "唯一节点", "assignee_type": "user", "assignee_value": "u3"}]},
            format="json",
        )
        assert updated.data["code"] == 1000
        assert ApprovalFlowNode.objects.filter(flow_id=flow_pk).count() == 1

    def test_flow_validation(self, auth_client):
        # 无节点
        no_node = auth_client.post(FLOWS_URL, {"name": "空", "code": "empty_nodes", "nodes": []}, format="json")
        assert no_node.status_code == 400
        # 节点顺序重复
        dup = auth_client.post(
            FLOWS_URL,
            {
                "name": "重复",
                "code": "dup_order",
                "nodes": [
                    {"name": "A", "order": 1, "assignee_type": "user", "assignee_value": "u1"},
                    {"name": "B", "order": 1, "assignee_type": "user", "assignee_value": "u2"},
                ],
            },
            format="json",
        )
        assert dup.status_code == 400
        # 条件运算符白名单
        bad_op = auth_client.post(
            FLOWS_URL,
            {
                "name": "非法条件",
                "code": "bad_condition",
                "nodes": [
                    {
                        "name": "A",
                        "assignee_type": "user",
                        "assignee_value": "u1",
                        "condition": {"field": "amount", "op": "regex", "value": ".*"},
                    }
                ],
            },
            format="json",
        )
        assert bad_op.status_code == 400
        # 角色节点缺 assignee_value
        no_value = auth_client.post(
            FLOWS_URL,
            {
                "name": "缺值",
                "code": "no_value",
                "nodes": [{"name": "A", "assignee_type": "role", "assignee_value": ""}],
            },
            format="json",
        )
        assert no_value.status_code == 400

    def test_batch_destroy_tolerates_malformed_pk(self, auth_client):
        """批量删除收到非法主键：进失败明细（HTTP 200），不因 UUID 解析把整批打成 500。"""
        flow = make_flow(code="batch_destroy_bad_pk")
        response = auth_client.post(f"{FLOWS_URL}/batch-destroy", ["not-a-uuid", str(flow.pk)], format="json")
        assert response.status_code == 200, response.data
        assert [row["pk"] for row in response.data["data"]["failures"]] == ["not-a-uuid"]
        assert response.data["data"]["success"] == [str(flow.pk)]
        assert not ApprovalFlow.objects.filter(pk=flow.pk).exists()

    def test_numeric_condition_value_required(self, auth_client):
        """数值运算符的条件值必须可转数值：引擎对转换失败按不命中跳节点，保存期拦截。"""
        payload = {
            "name": "数值条件",
            "code": "numeric_condition",
            "nodes": [
                {
                    "name": "A",
                    "assignee_type": "user",
                    "assignee_value": "u1",
                    "condition": {"field": "amount", "op": "gte", "value": "abc"},
                },
                {"name": "B", "order": 2, "assignee_type": "user", "assignee_value": "u2"},
            ],
        }
        assert auth_client.post(FLOWS_URL, payload, format="json").status_code == 400
        # 路由条件同口径：空串同样不可转数值
        payload["nodes"][0]["condition"] = {"field": "amount", "op": "gte", "value": 100}
        payload["nodes"][0]["routes"] = [{"condition": {"field": "amount", "op": "lt", "value": ""}, "target": 2}]
        assert auth_client.post(FLOWS_URL, payload, format="json").status_code == 400
        # 数字字符串合法（表单提交字符串，引擎按 float 解析）
        payload["nodes"][0]["routes"] = [{"condition": {"field": "amount", "op": "lt", "value": "200"}, "target": 2}]
        assert auth_client.post(FLOWS_URL, payload, format="json").data["code"] == 1000

    def test_rejects_backward_route_and_invalid_node_enums(self, auth_client):
        """反向路由会被引擎判环；非法枚举必须在保存期拒绝。"""
        payload = {
            "name": "反向路由",
            "code": "backward_route",
            "nodes": [
                {"name": "A", "order": 1, "assignee_type": "user", "assignee_value": "u1"},
                {
                    "name": "B",
                    "order": 2,
                    "assignee_type": "user",
                    "assignee_value": "u2",
                    "routes": [{"target": 1}],
                },
            ],
        }
        assert auth_client.post(FLOWS_URL, payload, format="json").status_code == 400

        payload["code"] = "invalid_assignee"
        payload["nodes"][1]["routes"] = []
        payload["nodes"][1]["assignee_type"] = "robot"
        assert auth_client.post(FLOWS_URL, payload, format="json").status_code == 400

        payload["code"] = "invalid_timeout_action"
        payload["nodes"][1]["assignee_type"] = "user"
        payload["nodes"][1]["timeout_action"] = "explode"
        assert auth_client.post(FLOWS_URL, payload, format="json").status_code == 400

    def test_flow_optimistic_lock(self, auth_client):
        """并发编辑：基线落后于当前行拒绝整单覆盖；携带最新基线或未携带基线正常保存。"""
        flow = make_flow(code="lock_flow", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "u1"}])
        # 基线是客户端回传的 updated_time 渲染串：构造一个必然过期的基线（避免同秒写入的计时依赖）
        stale = auth_client.patch(
            f"{FLOWS_URL}/{flow.pk}",
            {"name": "后写覆盖", "base_updated_time": "2000-01-01 00:00:00"},
            format="json",
        )
        assert stale.status_code == 400, stale.data
        assert ApprovalFlow.objects.get(pk=flow.pk).name == "流程-lock_flow"

        baseline = auth_client.get(f"{FLOWS_URL}/{flow.pk}").data["data"]["updated_time"]
        ok = auth_client.patch(
            f"{FLOWS_URL}/{flow.pk}",
            {"name": "刷新后再改", "base_updated_time": baseline},
            format="json",
        )
        assert ok.data["code"] == 1000, ok.data
        # 未携带基线（历史客户端）保持原语义，不拦截
        ok_none = auth_client.patch(f"{FLOWS_URL}/{flow.pk}", {"name": "无基线修改"}, format="json")
        assert ok_none.data["code"] == 1000

    def test_flow_delete_guard(self, auth_client, approver):
        flow = make_flow(
            code="delete_guard", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        # 无实例：可删除
        free_flow = make_flow(
            code="free_delete", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        assert auth_client.delete(f"{FLOWS_URL}/{free_flow.pk}").data["code"] == 1000

        # 有实例：拒绝删除（PROTECT 兜底，返回可读错误）
        applicant = UserInfo.objects.create_user(username="delete_guard_user", password="Test@123456")
        ApprovalInstance.objects.create(flow=flow, flow_name=flow.name, title="x", creator=applicant)
        refused = auth_client.delete(f"{FLOWS_URL}/{flow.pk}")
        assert refused.status_code == 400
        assert ApprovalFlow.objects.filter(pk=flow.pk).exists()

    def test_flow_update_allowed_with_pending_instance(self, auth_client, approver):
        """改版解锁：有 PENDING 实例时同样允许改节点（旧行收口留档，在途单不受影响）。"""
        flow = make_flow(
            code="pending_edit", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        applicant = UserInfo.objects.create_user(username="pending_edit_user", password="Test@123456")
        ApprovalInstance.objects.create(flow=flow, flow_name=flow.name, title="x", creator=applicant)
        response = auth_client.patch(
            f"{FLOWS_URL}/{flow.pk}",
            {
                "nodes": [
                    {
                        "name": "改节点",
                        "assignee_type": "user",
                        "assignee_value": "flow_approver",
                    }
                ]
            },
            format="json",
        )
        assert response.data["code"] == 1000, response.data
        assert ApprovalFlowNode.objects.filter(flow=flow).count() == 1  # 当前生效行
        assert ApprovalFlowNode.all_objects.filter(flow=flow).count() == 2  # 旧行收口留档
        assert response.data["data"]["nodes"][0]["name"] == "改节点"

    def test_flow_list_requires_permission(self, api_client, normal_user, role, menu_factory):
        api_client.force_authenticate(user=normal_user)
        denied = api_client.get(FLOWS_URL)
        assert denied.status_code == 403
        grant(role, menu_factory, "list:SystemApprovalFlow", "api/approval/approval-flows$", "GET")
        allowed = api_client.get(FLOWS_URL)
        assert allowed.data["code"] == 1000


class TestApprovalInstanceApi:
    """流程审批中心主链路。

    说明：字段权限为白名单制（无 FieldPermission 配置的角色序列化字段全裁剪），
    这里用超管账号覆盖 API 主链路（既有审批中心集成测试同口径），菜单 RBAC 与
    越权拒绝路径由 test_instance_menu_permission / 越权矩阵用例覆盖。
    """

    @pytest.fixture
    def applicant(self, db):
        return UserInfo.objects.create_superuser(
            username="flow_applicant_su", email="applicant@example.com", password="Test@123456"
        )

    @pytest.fixture
    def approver_client(self, approver, approver_role):
        """独立客户端（不能与申请人共用同一 APIClient：force_authenticate 会互相覆盖）。"""
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=approver)
        return client

    def test_instance_menu_permission(self, api_client, normal_user, role, menu_factory):
        """普通用户：无菜单权限 403；授权后可读列表（失败关闭）。"""
        api_client.force_authenticate(user=normal_user)
        assert api_client.get(INSTANCES_URL).status_code == 403
        grant(role, menu_factory, "list:SystemApprovalInstance", "api/approval/approval-instances$", "GET")
        allowed = api_client.get(INSTANCES_URL)
        assert allowed.data["code"] == 1000
        assert allowed.data["data"]["total"] == 0

    def test_full_lifecycle(self, applicant, approver_client, api_client, approver):
        flow = make_flow(
            code="lifecycle",
            nodes=[
                {"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"},
                {"name": "终审", "assignee_type": "user", "assignee_value": "flow_approver"},
            ],
            form_schema=[{"key": "days", "label": "天数", "type": "number", "required": True}],
        )
        api_client.force_authenticate(user=applicant)
        # 必填校验
        missing = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "请假", "form_data": {}}, format="json"
        )
        assert missing.status_code == 400
        # 正常发起
        created = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "请假申请", "form_data": {"days": 3}}, format="json"
        )
        assert created.data["code"] == 1000
        instance_pk = created.data["data"]["pk"]
        assert created.data["data"]["current_node_name"] == "初审"

        # 我的申请页签可见
        mine = api_client.get(INSTANCES_URL, {"scope": "mine"})
        assert mine.data["data"]["total"] == 1
        # 待办计数（申请人自己不计入）
        count = api_client.get(f"{INSTANCES_URL}/pending-count")
        assert count.data["data"]["pending"] == 0

        # 审批人：待办页签 1 条 + 计数 1
        pending = approver_client.get(INSTANCES_URL, {"scope": "pending"})
        assert pending.data["data"]["total"] == 1
        row = pending.data["data"]["results"][0]
        assert row["my_task"]["pk"]
        assert approver_client.get(f"{INSTANCES_URL}/pending-count").data["data"]["pending"] == 1

        # 通过首节点 → 流转到终审
        approved = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"comment": "同意"}, format="json")
        assert approved.data["code"] == 1000
        instance = ApprovalInstance.objects.get(pk=instance_pk)
        assert instance.current_node.name == "终审"
        # 已办页签可见
        assert approver_client.get(INSTANCES_URL, {"scope": "done"}).data["data"]["total"] == 1

        # 终审通过 → 结束
        final = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {}, format="json")
        assert final.data["code"] == 1000
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED
        # 详情：任务轨迹完整（首节点 1 条通过 + 终审 1 条通过）
        detail = approver_client.get(f"{INSTANCES_URL}/{instance_pk}")
        assert detail.data["code"] == 1000
        assert len(detail.data["data"]["tasks"]) == 2
        # 统计口径
        stats = approver_client.get(f"{INSTANCES_URL}/stats")
        assert stats.data["data"]["approved"] == 2

    def test_reject_requires_reason_and_cancel_flow(self, applicant, approver_client, api_client, approver):
        flow = make_flow(
            code="reject_api", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        api_client.force_authenticate(user=applicant)
        instance_pk = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "报销", "form_data": {}}, format="json"
        ).data["data"]["pk"]

        no_reason = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/reject", {}, format="json")
        assert no_reason.status_code == 400
        rejected = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/reject", {"reason": "超预算"}, format="json")
        assert rejected.data["code"] == 1000
        instance = ApprovalInstance.objects.get(pk=instance_pk)
        assert instance.status == ApprovalInstance.Status.REJECTED
        assert instance.reason == "超预算"

        # 已结束的申请不能再撤回
        cancelled = api_client.post(f"{INSTANCES_URL}/{instance_pk}/cancel", {}, format="json")
        assert cancelled.data["code"] == 1001

    def test_cancel_and_add_sign(self, applicant, approver_client, api_client, auth_client, approver):
        flow = make_flow(
            code="add_sign_api",
            nodes=[
                {
                    "name": "会签",
                    "approve_type": ApprovalFlowNode.ApproveType.AND,
                    "assignee_type": "user",
                    "assignee_value": "flow_approver",
                }
            ],
        )
        api_client.force_authenticate(user=applicant)
        instance_pk = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "加签", "form_data": {}}, format="json"
        ).data["data"]["pk"]

        # 加签新审批人（超管可代为加签）
        extra = UserInfo.objects.create_superuser(
            username="flow_extra", email="extra@example.com", password="Test@123456"
        )
        auth_client.post(f"{INSTANCES_URL}/{instance_pk}/add-sign", {"usernames": "flow_extra"}, format="json")
        assert ApprovalNodeTask.objects.filter(instance_id=instance_pk, assignee=extra, is_added=True).exists()

        # 会签：两个审批人都通过后才结束
        for user in (approver, extra):
            approver_client.force_authenticate(user=user)
            task = ApprovalNodeTask.objects.get(instance_id=instance_pk, assignee=user, status="PENDING")
            assert approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"task": str(task.pk)}, format="json")
        assert ApprovalInstance.objects.get(pk=instance_pk).status == ApprovalInstance.Status.APPROVED

        # 撤回：新建一单由申请人撤回
        instance_pk2 = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "撤回", "form_data": {}}, format="json"
        ).data["data"]["pk"]
        assert api_client.post(f"{INSTANCES_URL}/{instance_pk2}/cancel", {}, format="json").data["code"] == 1000
        assert ApprovalInstance.objects.get(pk=instance_pk2).status == ApprovalInstance.Status.CANCELLED

    def test_scope_isolation(self, applicant, approver_client, api_client, approver, role, menu_factory):
        """他人不可见：非参与用户（有列表权限）看不到实例（可见域收口）。"""
        flow = make_flow(
            code="isolation", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        api_client.force_authenticate(user=applicant)
        api_client.post(INSTANCES_URL, {"flow": str(flow.pk), "title": "隔离", "form_data": {}}, format="json")

        outsider = UserInfo.objects.create_user(username="flow_outsider", password="Test@123456")
        outsider.roles.add(role)
        grant(role, menu_factory, "list:SystemApprovalInstance", "api/approval/approval-instances$", "GET")
        api_client.force_authenticate(user=outsider)
        assert api_client.get(INSTANCES_URL).data["data"]["total"] == 0

    def test_batch_approve_and_reject(self, applicant, approver_client, api_client):
        flow = make_flow(
            code="batch_api", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        api_client.force_authenticate(user=applicant)
        first = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "第一单", "form_data": {}}, format="json"
        ).data["data"]["pk"]
        second = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "第二单", "form_data": {}}, format="json"
        ).data["data"]["pk"]

        approved = approver_client.post(
            f"{INSTANCES_URL}/batch-approve", {"pks": [first], "comment": "批量同意"}, format="json"
        )
        assert approved.data["data"]["succeeded"] == 1
        rejected = approver_client.post(
            f"{INSTANCES_URL}/batch-reject", {"pks": [second], "reason": "批量驳回"}, format="json"
        )
        assert rejected.data["data"]["succeeded"] == 1
        assert ApprovalInstance.objects.get(pk=first).status == ApprovalInstance.Status.APPROVED
        assert ApprovalInstance.objects.get(pk=second).status == ApprovalInstance.Status.REJECTED

    def test_batch_actions_report_unmatched_pks(self, applicant, approver_client, api_client, role, menu_factory):
        """勾选中不存在/越权的 pk 计入 failures 明细，不再静默丢弃（与勾选数对得上）。"""
        flow = make_flow(
            code="batch_unmatched", nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}]
        )
        api_client.force_authenticate(user=applicant)
        first = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "第一单", "form_data": {}}, format="json"
        ).data["data"]["pk"]
        second = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "第二单", "form_data": {}}, format="json"
        ).data["data"]["pk"]

        # 混合批：一单可处理 + 一个不存在的 pk
        missing_pk = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        approved = approver_client.post(
            f"{INSTANCES_URL}/batch-approve", {"pks": [first, missing_pk], "comment": "批量同意"}, format="json"
        )
        assert approved.data["data"]["succeeded"] == 1
        failures = approved.data["data"]["failures"]
        assert len(failures) == 1
        assert failures[0]["pk"] == missing_pk
        assert failures[0]["detail"]

        # 混合批：一单可处理 + 一个不存在的 pk（驳回同口径）
        rejected = approver_client.post(
            f"{INSTANCES_URL}/batch-reject", {"pks": [second, missing_pk], "reason": "批量驳回"}, format="json"
        )
        assert rejected.data["data"]["succeeded"] == 1
        assert len(rejected.data["data"]["failures"]) == 1

        # 越权：非参与用户（列表 + 批量动作权限点）对他人实例批量操作，整批进 failed 明细
        outsider = UserInfo.objects.create_user(username="flow_batch_outsider", password="Test@123456")
        outsider.roles.add(role)
        grant(role, menu_factory, "list:SystemApprovalInstance", "api/approval/approval-instances$", "GET")
        grant(
            role,
            menu_factory,
            "batchApprove:SystemApprovalInstance",
            "api/approval/approval-instances/batch-approve$",
            "POST",
        )
        from rest_framework.test import APIClient

        outsider_client = APIClient(HTTP_USER_AGENT="pytest-agent")
        outsider_client.force_authenticate(user=outsider)
        denied = outsider_client.post(
            f"{INSTANCES_URL}/batch-approve", {"pks": [first], "comment": "越权批量"}, format="json"
        )
        assert denied.data["data"]["succeeded"] == 0
        assert len(denied.data["data"]["failures"]) == 1
        assert denied.data["data"]["failures"][0]["pk"] == str(first)

    def test_batch_actions_normalize_invalid_uuid(self, approver_client):
        """非法 UUID 主键逐项进 failures，不再让 filter(pk__in) 抛 500，也不重复计数。"""
        resp = approver_client.post(
            f"{INSTANCES_URL}/batch-approve",
            {"pks": ["not-a-uuid", "123"], "comment": "批量同意"},
            format="json",
        )
        assert resp.status_code == 200, resp.data
        assert resp.data["code"] == 1000
        assert resp.data["data"]["succeeded"] == 0
        failures = resp.data["data"]["failures"]
        assert [item["pk"] for item in failures] == ["not-a-uuid", "123"]
        assert all(item["detail"] for item in failures)

    def test_batch_actions_reject_too_many_instances(self, approver_client):
        """批量入口有上限（200）：超限整体 400，不进入逐条循环。"""
        resp = approver_client.post(
            f"{INSTANCES_URL}/batch-approve",
            {"pks": [str(uuid.uuid4()) for _ in range(201)], "comment": "批量同意"},
            format="json",
        )
        assert resp.status_code == 400, resp.data

    def test_approve_rejects_invalid_task_uuid(self, applicant, approver_client, api_client):
        """指定 task 的非法 UUID 返回可读 400，不再抛 Django ValidationError（500）。"""
        flow = make_flow(
            code="invalid_task_uuid",
            nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}],
        )
        api_client.force_authenticate(user=applicant)
        instance_pk = api_client.post(
            INSTANCES_URL, {"flow": str(flow.pk), "title": "非法任务号", "form_data": {}}, format="json"
        ).data["data"]["pk"]
        resp = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"task": "not-a-uuid"}, format="json")
        assert resp.status_code == 400, resp.data

    # 二期：条件分支主链路 API + 版本列表/回滚 API

    def test_phase2_branch_api_lifecycle(self, api_client, applicant, approver_client, approver, menu_factory, role):
        """金额条件分支：小额走快车道直达归档节点，全程未经过大额终审。"""
        grant(role, menu_factory, "list:SystemApprovalFlow", "api/approval/approval-flows$", "GET")
        grant(role, menu_factory, "add:SystemApprovalFlow", "api/approval/approval-flows$", "POST")
        grant(role, menu_factory, "list:SystemApprovalInstance", "api/approval/approval-instances$", "GET")
        grant(role, menu_factory, "add:SystemApprovalInstance", "api/approval/approval-instances$", "POST")
        grant(role, menu_factory, "approve:SystemApprovalInstance", "api/approval/approval-instances/approve$", "POST")
        grant(role, menu_factory, "change:SystemApprovalFlow", "api/approval/approval-flows$", "PUT")
        api_client.force_authenticate(user=applicant)

        resp = api_client.post(
            FLOWS_URL,
            {
                "name": "分支流程",
                "code": "phase2_branch",
                "form_schema": [{"key": "amount", "label": "金额", "type": "number", "required": True}],
                "nodes": [
                    {"name": "初审", "order": 1, "assignee_type": "user", "assignee_value": "flow_approver"},
                    {
                        "name": "大额终审",
                        "order": 2,
                        "assignee_type": "user",
                        "assignee_value": "flow_approver",
                        "condition": {"field": "amount", "op": "gte", "value": 1000},
                    },
                    {
                        "name": "小额出口",
                        "order": 3,
                        "assignee_type": "user",
                        "assignee_value": "flow_approver",
                        "routes": [{"condition": {"field": "amount", "op": "lt", "value": 1000}, "target": 4}],
                    },
                    {"name": "归档", "order": 4, "assignee_type": "user", "assignee_value": "flow_approver"},
                ],
            },
            format="json",
        )
        assert resp.status_code == 200, resp.data
        flow_pk = resp.data["data"]["pk"]

        resp = api_client.post(
            INSTANCES_URL, {"flow": flow_pk, "title": "小额单", "form_data": {"amount": 100}}, format="json"
        )
        assert resp.status_code == 200, resp.data
        instance_pk = resp.data["data"]["pk"]
        # 初审通过 → 进入节点 3
        task1 = ApprovalNodeTask.objects.get(instance_id=instance_pk, node_order=1, assignee=approver)
        assert (
            approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"task": str(task1.pk)}, format="json").data[
                "code"
            ]
            == 1000
        )
        assert ApprovalInstance.objects.get(pk=instance_pk).current_node.order == 3
        # 节点 3 通过 → 路由直达节点 4 → 归档通过后结束
        task3 = ApprovalNodeTask.objects.get(instance_id=instance_pk, node_order=3, assignee=approver)
        approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"task": str(task3.pk)}, format="json")
        task4 = ApprovalNodeTask.objects.get(instance_id=instance_pk, node_order=4, assignee=approver)
        approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"task": str(task4.pk)}, format="json")
        assert ApprovalInstance.objects.get(pk=instance_pk).status == ApprovalInstance.Status.APPROVED
        assert ApprovalNodeTask.objects.filter(instance_id=instance_pk, node_order=2).exists() is False

    def test_phase2_versions_and_rollback_api(self, api_client, applicant, approver, menu_factory, role):
        """版本列表 + 回滚 API：有 PENDING 实例时同样允许（在途单按自身版本走完）。"""
        grant(role, menu_factory, "list:SystemApprovalFlow", "api/approval/approval-flows$", "GET")
        grant(role, menu_factory, "add:SystemApprovalFlow", "api/approval/approval-flows$", "POST")
        grant(role, menu_factory, "change:SystemApprovalFlow", "api/approval/approval-flows$", "PUT")
        grant(role, menu_factory, "list:SystemApprovalInstance", "api/approval/approval-instances$", "GET")
        grant(role, menu_factory, "add:SystemApprovalInstance", "api/approval/approval-instances$", "POST")
        api_client.force_authenticate(user=applicant)

        resp = api_client.post(
            FLOWS_URL,
            {
                "name": "版本流程",
                "code": "phase2_ver",
                "nodes": [{"name": "节点一", "order": 1, "assignee_type": "user", "assignee_value": "flow_approver"}],
            },
            format="json",
        )
        flow_pk = resp.data["data"]["pk"]

        # 变更定义 → v2
        api_client.put(
            f"{FLOWS_URL}/{flow_pk}",
            {
                "name": "版本流程",
                "code": "phase2_ver",
                "nodes": [
                    {"name": "节点一", "order": 1, "assignee_type": "user", "assignee_value": "flow_approver"},
                    {"name": "节点二", "order": 2, "assignee_type": "user", "assignee_value": "flow_approver"},
                ],
            },
            format="json",
        )
        versions = api_client.get(f"{FLOWS_URL}/{flow_pk}/versions").data["data"]
        assert [item["version"] for item in versions] == [2, 1]

        # 有 PENDING 实例：改版解锁——回滚同样允许（节点恢复为 1 个 + 落 v3）
        created = api_client.post(INSTANCES_URL, {"flow": flow_pk, "title": "在途单", "form_data": {}}, format="json")
        assert created.data["code"] == 1000, created.data
        instance_pk = created.data["data"]["pk"]
        rolled = api_client.post(f"{FLOWS_URL}/{flow_pk}/rollback", {"version": 1, "remark": "恢复初始"}, format="json")
        assert rolled.data["code"] == 1000, rolled.data
        detail = api_client.get(f"{FLOWS_URL}/{flow_pk}").data["data"]
        assert len(detail["nodes"]) == 1
        versions = api_client.get(f"{FLOWS_URL}/{flow_pk}/versions").data["data"]
        assert versions[0]["version"] == 3

        # 回滚版本与说明经 body 提交
        rolled_again = api_client.post(
            f"{FLOWS_URL}/{flow_pk}/rollback", {"version": 2, "remark": "按body回滚"}, format="json"
        )
        assert rolled_again.data["code"] == 1000, rolled_again.data
        detail = api_client.get(f"{FLOWS_URL}/{flow_pk}").data["data"]
        assert len(detail["nodes"]) == 2

        # 在途单仍钉住 v2：按 v2 的两节点定义推进（回滚只影响之后的单）
        instance = ApprovalInstance.objects.get(pk=instance_pk)
        assert instance.flow_version == 2
        effective_v2 = ApprovalFlowNode.all_objects.filter(flow_id=flow_pk, version_from__lte=2).filter(
            Q(version_to__isnull=True) | Q(version_to__gt=2)
        )
        assert effective_v2.count() == 2

    def test_post_assignee_lifecycle(self, applicant, auth_client, approver_client, api_client, approver):
        """post 节点全链路：API 建含岗位节点流程 → 发起解析在岗用户 → 审批通过。"""
        from identity.models import Post

        post = Post.objects.create(name="安全员", code="api_post_security")
        approver.posts.add(post)

        created = auth_client.post(
            FLOWS_URL,
            {
                "name": "岗位流程",
                "code": "post_lifecycle",
                "form_schema": [{"key": "days", "label": "天数", "type": "number", "required": True}],
                "nodes": [{"name": "安全审批", "assignee_type": "post", "assignee_value": post.code}],
            },
            format="json",
        )
        assert created.data["code"] == 1000, created.data
        flow_pk = created.data["data"]["pk"]

        api_client.force_authenticate(user=applicant)
        submitted = api_client.post(
            INSTANCES_URL, {"flow": str(flow_pk), "title": "岗位审批申请", "form_data": {"days": 1}}, format="json"
        )
        assert submitted.data["code"] == 1000, submitted.data
        instance_pk = submitted.data["data"]["pk"]
        # 岗位成员被解析为候选审批人并进入待办
        assert ApprovalNodeTask.objects.filter(instance_id=instance_pk, assignee=approver).exists()
        assert approver_client.get(INSTANCES_URL, {"scope": "pending"}).data["data"]["total"] == 1

        approved = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"comment": "同意"}, format="json")
        assert approved.data["code"] == 1000
        instance = ApprovalInstance.objects.get(pk=instance_pk)
        assert instance.status == ApprovalInstance.Status.APPROVED


class TestApprovalFlowP2Actions:
    """三件 API 面：超时动作契约（timeout_action 落定义）+ 退回 + 减签。"""

    @pytest.fixture
    def applicant(self, db):
        return UserInfo.objects.create_superuser(
            username="flow_p2_applicant", email="p2@example.com", password="Test@123456"
        )

    @pytest.fixture
    def approver_client(self, approver, approver_role):
        from rest_framework.test import APIClient

        client = APIClient(HTTP_USER_AGENT="pytest-agent")
        client.force_authenticate(user=approver)
        return client

    def _start(self, api_client, flow, title="流程申请"):
        api_client.force_authenticate(user=UserInfo.objects.get(username="flow_p2_applicant"))
        created = api_client.post(INSTANCES_URL, {"flow": str(flow.pk), "title": title, "form_data": {}}, format="json")
        assert created.data["code"] == 1000, created.data
        return created.data["data"]["pk"]

    def test_flow_definition_accepts_timeout_action(self, auth_client):
        """节点定义面：timeout_action 进序列化器与版本快照（none 默认）。"""
        created = auth_client.post(
            FLOWS_URL,
            {
                "name": "超时动作流程",
                "code": "p2_timeout_action",
                "form_schema": [],
                "nodes": [
                    {"name": "初审", "assignee_type": "user", "assignee_value": "u1", "timeout_hours": 2},
                    {
                        "name": "终审",
                        "order": 2,
                        "assignee_type": "user",
                        "assignee_value": "u2",
                        "timeout_hours": 4,
                        "timeout_action": "approve",
                    },
                ],
            },
            format="json",
        )
        assert created.data["code"] == 1000, created.data
        flow_pk = created.data["data"]["pk"]
        nodes = {row["name"]: row for row in created.data["data"]["nodes"]}
        # choices 字段序列化为 {value, label}
        assert nodes["终审"]["timeout_action"]["value"] == "approve"
        assert nodes["初审"]["timeout_action"]["value"] == "none"
        # 版本快照同步携带（回滚保真）
        snapshot = ApprovalFlow.objects.get(pk=flow_pk).versions.get(version=1).snapshot
        assert snapshot["nodes"][1]["timeout_action"] == "approve"

    def test_return_api_roundtrip(self, applicant, approver_client, api_client, approver):
        """退回 API：原因必填 → 缺省退回上一途经节点 → 详情轨迹与可退回列表一致。"""
        flow = make_flow(
            code="p2_return_api",
            nodes=[
                {"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"},
                {"name": "终审", "assignee_type": "user", "assignee_value": "flow_approver"},
            ],
        )
        instance_pk = self._start(api_client, flow, "退回API申请")

        approved = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"comment": "同意"}, format="json")
        assert approved.data["code"] == 1000

        # 可退回节点：已途经、非当前（当前 = 终审）
        targets = approver_client.get(f"{INSTANCES_URL}/{instance_pk}/return-targets")
        assert targets.data["code"] == 1000
        assert [row["name"] for row in targets.data["data"]] == ["初审"]

        # 原因必填（400 校验层）
        missing = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/return", {}, format="json")
        assert missing.status_code == 400

        returned = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/return", {"reason": "材料不全"}, format="json")
        assert returned.data["code"] == 1000, returned.data
        assert returned.data["data"]["current_node"] == "初审"

        instance = ApprovalInstance.objects.get(pk=instance_pk)
        assert instance.status == ApprovalInstance.Status.PENDING
        assert instance.current_node.name == "初审"
        assert instance.tasks.filter(node_order=1, status=ApprovalNodeTask.Status.PENDING).exists()
        cancelled = instance.tasks.filter(node_order=2, status=ApprovalNodeTask.Status.CANCELLED).first()
        assert "材料不全" in (cancelled.comment or "")

        # 退回后重开待办可继续审批至终态
        reopened = instance.tasks.get(node_order=1, status=ApprovalNodeTask.Status.PENDING, assignee=approver)
        ok = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"comment": "重新通过"}, format="json")
        assert ok.data["code"] == 1000
        final = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {}, format="json")
        assert final.data["code"] == 1000
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED
        assert reopened

    def test_remove_sign_api_roundtrip(self, applicant, approver_client, api_client, approver, normal_user):
        """减签 API：加签后移除追加候选 → 会签所需人数降低 → 剩余通过即流转。"""
        flow = make_flow(
            code="p2_rmsign_api",
            nodes=[
                {
                    "name": "会签",
                    "approve_type": ApprovalFlowNode.ApproveType.AND,
                    "assignee_type": "user",
                    "assignee_value": "flow_approver",
                }
            ],
        )
        instance_pk = self._start(api_client, flow, "减签API申请")

        added = approver_client.post(
            f"{INSTANCES_URL}/{instance_pk}/add-sign", {"usernames": normal_user.username}, format="json"
        )
        assert added.data["code"] == 1000, added.data
        instance = ApprovalInstance.objects.get(pk=instance_pk)
        added_task = instance.tasks.get(
            node=instance.current_node, is_added=True, status=ApprovalNodeTask.Status.PENDING
        )

        removed = approver_client.post(
            f"{INSTANCES_URL}/{instance_pk}/remove-sign",
            {"task": str(added_task.pk), "comment": "不用会审了"},
            format="json",
        )
        assert removed.data["code"] == 1000, removed.data
        assert removed.data["data"]["node_progress"]["total"] == 1

        added_task.refresh_from_db()
        assert added_task.status == ApprovalNodeTask.Status.CANCELLED
        assert "不用会审了" in (added_task.comment or "")

        approved = approver_client.post(f"{INSTANCES_URL}/{instance_pk}/approve", {"comment": "同意"}, format="json")
        assert approved.data["code"] == 1000
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED

    def test_invalid_task_pk_on_remove_sign_and_return(self, applicant, api_client, approver_client):
        """减签/退回收到非法 task 主键时按「任务不存在」返回，不把畸形串送进 ORM。"""
        flow = make_flow(
            code="p2_bad_task_pk",
            nodes=[{"name": "初审", "assignee_type": "user", "assignee_value": "flow_approver"}],
        )
        instance_pk = self._start(api_client, flow, "非法主键申请")
        removed = approver_client.post(
            f"{INSTANCES_URL}/{instance_pk}/remove-sign", {"task": "not-a-uuid"}, format="json"
        )
        assert removed.status_code == 200
        assert removed.data["code"] == 1001
        returned = approver_client.post(
            f"{INSTANCES_URL}/{instance_pk}/return",
            {"reason": "退回", "task": "not-a-uuid"},
            format="json",
        )
        assert returned.status_code == 200
        assert returned.data["code"] == 1001
