# -*- coding: utf-8 -*-
"""审批状态机固化：状态 × 动作 × 前置条件 × 终态 的迁移守护。

两套引擎同域并存（拦截式一次性令牌 / 业务表单流程引擎），状态与动作面互不相同。
本文件把两者的迁移矩阵落成可执行断言：合法迁移必须成功、非法迁移必须被既有守卫
拒绝、关键不变量必须成立。只固化现有行为，不引入新机制。

固定口径：
- 不依赖真实时钟的推进语义——超时类动作显式传 ``now``，或把 ``created_time`` 前移
  越过阈值；
- 文案断言统一走 ``str(gettext(...))``：本机（已编译 .mo）为中文、CI 未编译时为
  英文，写死任一种都会跨环境假红。
"""

import datetime

import pytest
from django.utils import timezone
from django.utils.translation import gettext as _gettext
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.request import Request as DRFRequest
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.viewsets import ViewSet

from approval.models.approval import (
    ApprovalFlow,
    ApprovalFlowNode,
    ApprovalInstance,
    ApprovalNodeTask,
    ApprovalRequest,
)
from approval.models.approval_rule import (
    ApprovalRequestStep,
    ApprovalRequestStepAction,
    ApprovalRule,
    ApprovalRuleLevel,
)
from approval.services.approval import (
    approve_request,
    cancel_request,
    consume_approval,
    expire_pending_approvals,
    reject_request,
)
from approval.services.approval_flow import (
    add_sign,
    approve_task,
    cancel_instance,
    create_instance,
    node_progress_for,
    reject_task,
    remove_sign,
    return_instance,
    returnable_nodes,
    transfer_task,
    urge_instance,
)
from common.core.approval import ApprovalRequired
from common.core.config import SysConfig
from common.core.response import ApiResponse
from identity.models import UserInfo, UserRole

pytestmark = pytest.mark.django_db

FLOW_PENDING = ApprovalInstance.Status.PENDING
TASK_PENDING = ApprovalNodeTask.Status.PENDING
REQ_PENDING = ApprovalRequest.Status.PENDING


# ---------------------------------------------------------------- 流程引擎固定件


@pytest.fixture
def approver_role(db):
    return UserRole.objects.create(name="审批人", code="st_approver_role")


@pytest.fixture
def applicant(db):
    return UserInfo.objects.create_user(username="st_applicant", password="Test@123456", nickname="申请人")


@pytest.fixture
def approver(approver_role):
    user = UserInfo.objects.create_user(username="st_approver1", password="Test@123456", nickname="审批人一")
    user.roles.add(approver_role)
    return user


@pytest.fixture
def approver2(approver_role):
    user = UserInfo.objects.create_user(username="st_approver2", password="Test@123456", nickname="审批人二")
    user.roles.add(approver_role)
    return user


@pytest.fixture
def approver3(approver_role):
    user = UserInfo.objects.create_user(username="st_approver3", password="Test@123456", nickname="审批人三")
    user.roles.add(approver_role)
    return user


@pytest.fixture
def outsider(db):
    return UserInfo.objects.create_user(username="st_outsider", password="Test@123456", nickname="局外人")


def make_flow(code, nodes=None):
    """构造流程定义（默认单节点、角色审批人 = st_approver_role 成员）。"""
    flow = ApprovalFlow.objects.create(name=f"流程-{code}", code=code, form_schema=[], is_active=True)
    for index, node in enumerate(nodes if nodes is not None else [{"name": "初审"}]):
        ApprovalFlowNode.objects.create(
            flow=flow,
            name=node.get("name") or f"节点{index + 1}",
            order=node.get("order") or index + 1,
            approve_type=node.get("approve_type") or ApprovalFlowNode.ApproveType.OR,
            approve_ratio=node.get("approve_ratio", 100),
            assignee_type=node.get("assignee_type") or ApprovalFlowNode.AssigneeType.ROLE,
            assignee_value=node.get("assignee_value", "st_approver_role"),
            condition={},
            routes=[],
            timeout_hours=node.get("timeout_hours") or 0,
        )
    return flow


def _user_node(name, order, username, approve_type=None, ratio=100):
    """指定用户审批节点的简写（顺序与候选人可预期）。"""
    node = {
        "name": name,
        "order": order,
        "assignee_type": ApprovalFlowNode.AssigneeType.USER,
        "assignee_value": username,
        "approve_ratio": ratio,
    }
    if approve_type:
        node["approve_type"] = approve_type
    return node


def _task(instance, node_order, assignee):
    return instance.tasks.get(node_order=node_order, assignee=assignee, status=TASK_PENDING)


# ---------------------------------------------------------------- 流程引擎：合法迁移


class TestFlowLegalTransitions:
    def test_submit_enters_first_node(self, applicant, approver, approver2):
        """无 → PENDING：实例钉在首节点，候选各落一条 PENDING 待办。"""
        flow = make_flow("st_submit")
        instance, error = create_instance(flow=flow, applicant=applicant, title="请假", form_data={})
        assert error is None
        instance.refresh_from_db()
        assert instance.status == FLOW_PENDING
        assert instance.current_node_id == flow.nodes.get(order=1).pk
        assert set(instance.tasks.values_list("assignee", flat=True)) == {approver.pk, approver2.pk}
        assert instance.tasks.filter(status=TASK_PENDING).count() == 2

    def test_or_approve_advances_then_finishes_approved(self, applicant, approver, approver2):
        """PENDING → PENDING（换节点）→ APPROVED：终态清空 current_node 并落 finished_at。"""
        flow = make_flow("st_or_advance", [{"name": "初审"}, _user_node("终审", 2, "st_approver1")])
        instance, error = create_instance(flow=flow, applicant=applicant, title="报销", form_data={})
        assert error is None

        ok, detail = approve_task(_task(instance, 1, approver).pk, approver, "同意")
        assert ok, detail
        instance.refresh_from_db()
        assert instance.status == FLOW_PENDING
        assert instance.current_node.order == 2
        # 或签：同节点其余待办作废（不再留在待办列表）
        assert instance.tasks.filter(node_order=1, status=ApprovalNodeTask.Status.CANCELLED).count() == 1

        ok, detail = approve_task(_task(instance, 2, approver).pk, approver, "同意")
        assert ok, detail
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED
        assert instance.current_node is None
        assert instance.finished_at is not None

    def test_reject_finishes_rejected_and_cancels_pending(self, applicant, approver, approver2):
        """PENDING → REJECTED：驳回即终止，其余待办全部作废，原因落库。"""
        flow = make_flow("st_reject", [{"name": "初审"}, _user_node("终审", 2, "st_approver1")])
        instance, _error = create_instance(flow=flow, applicant=applicant, title="驳回单", form_data={})
        ok, detail = reject_task(_task(instance, 1, approver).pk, approver, "材料不全")
        assert ok, detail
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.REJECTED
        assert instance.reason == "材料不全"
        assert instance.current_node is None
        assert instance.tasks.filter(status=TASK_PENDING).count() == 0

    def test_cancel_only_applicant_finishes_cancelled(self, applicant, approver, approver2):
        """PENDING → CANCELLED：撤回后无遗留待办，也不产生新任务行。"""
        flow = make_flow("st_cancel")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="撤回单", form_data={})
        total = instance.tasks.count()
        ok, detail = cancel_instance(instance, applicant)
        assert ok, detail
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.CANCELLED
        assert instance.tasks.filter(status=TASK_PENDING).count() == 0
        assert instance.tasks.count() == total  # 撤回不新增任务行
        assert returnable_nodes(instance) == []  # 终态不可再退回

    def test_return_reopens_previous_node_keeping_pending(self, applicant, approver, approver2):
        """PENDING → PENDING（回退节点）：当前节点待办作废，目标节点重新建待办。"""
        flow = make_flow("st_return", [_user_node("初审", 1, "st_approver1"), _user_node("终审", 2, "st_approver2")])
        instance, _error = create_instance(flow=flow, applicant=applicant, title="退回单", form_data={})
        assert approve_task(_task(instance, 1, approver).pk, approver)[0]
        instance.refresh_from_db()
        assert returnable_nodes(instance) == [{"order": 1, "name": "初审"}]

        ok, detail = return_instance(instance, approver2, "金额有误")
        assert ok, detail
        instance.refresh_from_db()
        assert instance.status == FLOW_PENDING
        assert instance.current_node.order == 1
        assert instance.tasks.get(node_order=2).status == ApprovalNodeTask.Status.CANCELLED
        reopened = instance.tasks.get(node_order=1, status=TASK_PENDING)
        assert reopened.assignee_id == approver.pk
        assert returnable_nodes(instance) == [{"order": 2, "name": "终审"}]

    def test_urge_throttled_after_first_success(self, applicant, approver, outsider):
        """催办：非申请人被拒、首次成功、窗口内重复被节流（同一实例只发一次）。"""
        from approval.services.approval_flow.extra_actions import URGE_THROTTLE_SECONDS

        flow = make_flow("st_urge")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="催办单", form_data={})
        ok, detail = urge_instance(instance, outsider)
        assert not ok
        assert detail == str(_gettext("Only the applicant can urge the application"))
        assert urge_instance(instance, applicant)[0]
        ok, detail = urge_instance(instance, applicant)
        assert not ok
        assert detail == str(_gettext("Please do not urge repeatedly within {} minutes")).format(
            URGE_THROTTLE_SECONDS // 60
        )


# ---------------------------------------------------------------- 流程引擎：非法迁移


class TestFlowIllegalTransitions:
    def test_missing_task_rejected(self, applicant, approver, approver2):
        """任务不存在：直接拒绝，不落任何写入。"""
        flow = make_flow("st_missing_task")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        ok, detail = approve_task("00000000-0000-0000-0000-000000000000", approver)
        assert not ok
        assert detail == str(_gettext("The task does not exist"))
        assert instance.tasks.filter(status=TASK_PENDING).count() == 2  # 无人被误处理

    def test_processed_task_rejected(self, applicant, approver):
        """重复动作：同一任务只能通过一次，之后驳回也被拒。"""
        flow = make_flow("st_processed", [{"name": "初审"}, {"name": "终审"}])
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        task = _task(instance, 1, approver)
        assert approve_task(task.pk, approver)[0]
        ok, detail = approve_task(task.pk, approver)
        assert not ok
        assert detail == str(_gettext("The task has been processed"))
        ok, detail = reject_task(task.pk, approver, "改主意了")
        assert not ok
        assert detail == str(_gettext("The task has been processed"))
        task.refresh_from_db()
        assert task.status == ApprovalNodeTask.Status.APPROVED  # 终态不被覆盖

    def test_non_assignee_rejected(self, applicant, approver, outsider):
        """非参与人：非指派人不能处理他人待办（超管也不例外）。"""
        flow = make_flow("st_non_assignee")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        ok, detail = approve_task(_task(instance, 1, approver).pk, outsider)
        assert not ok
        assert detail == str(_gettext("This task is not assigned to you"))

    def test_applicant_self_approval_rejected(self, applicant, approver):
        """自审拦截：即使被指派（历史脏数据）也不能审批自己的申请。"""
        flow = make_flow("st_self", [_user_node("初审", 1, "st_approver1")])
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        node = flow.nodes.get(order=1)
        task = ApprovalNodeTask.objects.create(
            instance=instance, node=node, node_name=node.name, node_order=node.order, assignee=applicant
        )
        ok, detail = approve_task(task.pk, applicant)
        assert not ok
        assert detail == str(_gettext("The applicant cannot approve their own application"))

    def test_task_outside_current_node_rejected(self, applicant, approver, approver2):
        """活动节点校验：已离开节点的残留待办不能再被处理（不驱动推进）。"""
        flow = make_flow(
            "st_stale_node", [_user_node("初审", 1, "st_approver1"), _user_node("终审", 2, "st_approver1")]
        )
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        assert approve_task(_task(instance, 1, approver).pk, approver)[0]
        instance.refresh_from_db()
        stale_node = flow.nodes.get(order=1)
        stale = ApprovalNodeTask.objects.create(
            instance=instance, node=stale_node, node_name=stale_node.name, node_order=1, assignee=approver2
        )
        ok, detail = approve_task(stale.pk, approver2)
        assert not ok
        assert detail == str(_gettext("The task is not in the current node"))
        instance.refresh_from_db()
        assert instance.current_node.order == 2  # 未被误推进

    def test_finished_instance_rejects_pending_task(self, applicant, approver):
        """实例不在途：终态实例上的残留待办只能被拒，不能借它再推进/落终态。"""
        flow = make_flow("st_finished")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        task = _task(instance, 1, approver)
        ApprovalInstance.objects.filter(pk=instance.pk).update(status=ApprovalInstance.Status.CANCELLED)
        ok, detail = approve_task(task.pk, approver)
        assert not ok
        assert detail == str(_gettext("The application has been finished"))

    def test_cancel_guards_non_applicant_and_finished(self, applicant, approver, outsider):
        """撤回：非申请人被拒；终态不可再撤回。"""
        flow = make_flow("st_cancel_guard")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        ok, detail = cancel_instance(instance, outsider)
        assert not ok
        assert detail == str(_gettext("Only the applicant can cancel the application"))

        assert cancel_instance(instance, applicant)[0]
        instance.refresh_from_db()
        ok, detail = cancel_instance(instance, applicant)
        assert not ok
        assert detail == str(_gettext("Only pending applications can be cancelled"))

    def test_reject_requires_reason(self, applicant, approver):
        """驳回原因必填（空白视为未填）。"""
        flow = make_flow("st_reject_reason")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        task = _task(instance, 1, approver)
        ok, detail = reject_task(task.pk, approver, "   ")
        assert not ok
        assert detail == str(_gettext("Rejection reason is required"))
        task.refresh_from_db()
        assert task.status == TASK_PENDING  # 被拒的请求不落写入

    def test_return_guards(self, applicant, approver, outsider):
        """退回：原因必填 / 非参与人 / 首节点无可退目标 / 未途经节点不可退。"""
        flow = make_flow(
            "st_return_guard", [_user_node("初审", 1, "st_approver1"), _user_node("终审", 2, "st_approver1")]
        )
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})

        ok, detail = return_instance(instance, approver, "  ")
        assert not ok
        assert detail == str(_gettext("Return reason is required"))
        ok, detail = return_instance(instance, outsider, "退回")
        assert not ok
        assert detail == str(_gettext("Only the current node approvers can return the application"))
        ok, detail = return_instance(instance, approver, "退回")  # 首个节点无更早节点
        assert not ok
        assert detail == str(_gettext("There is no earlier node to return to"))

        assert approve_task(_task(instance, 1, approver).pk, approver)[0]
        ok, detail = return_instance(instance, approver, "退回", target_order=2)  # 未途经的目标
        assert not ok
        assert detail == str(_gettext("The return target must be an earlier node that has been visited"))

    def test_transfer_guards(self, applicant, approver, approver2, outsider):
        """转交：非处理人被拒 / 已处理被拒 / 不能转给申请人 / 不能转给已在节点者。"""
        flow = make_flow("st_transfer_guard")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        task = _task(instance, 1, approver)

        ok, detail = transfer_task(task.pk, outsider, "st_approver2")
        assert not ok
        assert detail == str(_gettext("This task is not assigned to you"))
        ok, detail = transfer_task(task.pk, approver, "st_applicant")
        assert not ok
        assert detail == str(_gettext("The applicant cannot approve their own application"))
        ok, detail = transfer_task(task.pk, approver, "st_approver2")
        assert not ok
        assert detail == str(_gettext("The selected approver is already in the node"))

        assert approve_task(task.pk, approver)[0]
        ok, detail = transfer_task(task.pk, approver, "st_outsider")
        assert not ok
        assert detail == str(_gettext("The task has been processed"))

    def test_add_and_remove_sign_guards(self, applicant, approver, approver2, outsider):
        """加签/减签：非参与人、或签节点、非加签行各自被拒。"""
        and_flow = make_flow("st_sign_guard_and", [{"name": "会签", "approve_type": ApprovalFlowNode.ApproveType.AND}])
        and_instance, _error = create_instance(flow=and_flow, applicant=applicant, title="x", form_data={})
        ok, detail = add_sign(and_instance, outsider, "st_outsider")
        assert not ok
        assert detail == str(_gettext("Only the current node approvers can counter-sign"))
        # 流程定义解析出的初始候选不属「加签所得」：不能通过减签改写
        ok, detail = remove_sign(and_instance, approver, _task(and_instance, 1, approver2).pk)
        assert not ok
        assert detail == str(_gettext("Only tasks added by counter-sign can be removed"))

        or_flow = make_flow("st_sign_guard_or")
        or_instance, _error = create_instance(flow=or_flow, applicant=applicant, title="y", form_data={})
        ok, detail = add_sign(or_instance, approver, "st_outsider")  # 或签节点加签无约束力
        assert not ok
        assert "OR-sign" in detail or "或签" in detail

    def test_create_instance_requires_available_node(self, applicant):
        """发起前置：无可用节点 / 流程停用一律拒绝，不产生 PENDING 空壳单。"""
        empty = ApprovalFlow.objects.create(name="空流程", code="st_empty", form_schema=[])
        instance, error = create_instance(flow=empty, applicant=applicant, title="x", form_data={})
        assert instance is None
        assert error == str(_gettext("The flow has no available node"))
        disabled = make_flow("st_disabled")
        disabled.is_active = False
        disabled.save(update_fields=["is_active"])
        instance, error = create_instance(flow=disabled, applicant=applicant, title="x", form_data={})
        assert instance is None
        assert error == str(_gettext("The flow is disabled"))
        assert ApprovalInstance.objects.count() == 0


# ---------------------------------------------------------------- 流程引擎：主键归一

#: 形态非法的任务主键（None 在原实现会让 filter 抛「不能把 None 当查询值」）
_MALFORMED_PKS = ("not-a-uuid", "123", "  ", None, object())


class TestTaskPkNormalization:
    """引擎入口的主键归一：畸形主键按「任务不存在」拒绝，不抛 Django ValidationError。

    视图层早已归一主键，但引擎入口同时被定时任务与二开代码直接调用：畸形串进
    ``filter`` 会在查询集求值时抛 500（DRF 异常处理器覆盖不到）。这里逐个入口断言
    返回可读业务错误、且不留下任何写入。
    """

    def test_approve_and_reject_tolerate_malformed_pk(self, applicant, approver, approver2):
        flow = make_flow("st_bad_pk_approve")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        for bad_pk in _MALFORMED_PKS:
            ok, detail = approve_task(bad_pk, approver)
            assert not ok
            assert str(detail) == str(_gettext("The task does not exist"))
            ok, detail = reject_task(bad_pk, approver, "资料不全")
            assert not ok
            assert str(detail) == str(_gettext("The task does not exist"))
        assert instance.tasks.filter(status=TASK_PENDING).count() == 2  # 未误伤任何待办

    def test_transfer_tolerates_malformed_pk(self, applicant, approver, approver2):
        flow = make_flow("st_bad_pk_transfer")
        create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        for bad_pk in _MALFORMED_PKS:
            ok, detail = transfer_task(bad_pk, approver, "st_approver2")
            assert not ok
            assert str(detail) == str(_gettext("The task does not exist"))

    def test_remove_sign_tolerates_malformed_pk(self, applicant, approver, approver2):
        flow = make_flow("st_bad_pk_remove_sign", [{"name": "会签", "approve_type": ApprovalFlowNode.ApproveType.AND}])
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        for bad_pk in _MALFORMED_PKS:
            ok, detail = remove_sign(instance, approver, bad_pk)
            assert not ok
            assert str(detail) == str(_gettext("The task does not exist"))

    def test_return_tolerates_malformed_pk(self, applicant, approver):
        flow = make_flow("st_bad_pk_return")
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        # 空值不进入校验分支（语义 = 未指定待办），只覆盖 truthy 的畸形形态
        for bad_pk in ("not-a-uuid", "123", "  ", object()):
            ok, detail = return_instance(instance, approver, "退回", task_pk=bad_pk)
            assert not ok
            assert str(detail) == str(_gettext("The task does not exist"))
        instance.refresh_from_db()
        assert instance.status == FLOW_PENDING
        assert instance.current_node.order == 1


# ---------------------------------------------------------------- 流程引擎：不变量


class TestFlowInvariants:
    def test_terminal_instance_not_regressable(self, applicant, approver, approver2, outsider):
        """终态不可回退：通过后再退回 / 撤回 / 加签 / 再审批全部被拒，终态与时间不变。"""
        flow = make_flow("st_terminal", [_user_node("初审", 1, "st_approver1")])
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        assert approve_task(_task(instance, 1, approver).pk, approver)[0]
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED
        finished_at = instance.finished_at

        assert not return_instance(instance, outsider, "退回")[0]
        assert not cancel_instance(instance, applicant)[0]
        assert not add_sign(instance, approver, "st_approver2")[0]
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED
        assert instance.finished_at == finished_at
        assert instance.current_node is None

    def test_ratio_threshold_consistent_with_progress(self, applicant, approver, approver2, approver3):
        """比例会签计数口径：达标线 = ceil(总数 × ratio)，达标前等待、达标后推进。"""
        flow = make_flow(
            "st_ratio", [{"name": "比例会签", "approve_type": ApprovalFlowNode.ApproveType.RATIO, "approve_ratio": 50}]
        )
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        assert instance.tasks.filter(status=TASK_PENDING).count() == 3

        assert approve_task(_task(instance, 1, approver).pk, approver)[0]
        instance.refresh_from_db()
        assert instance.status == FLOW_PENDING  # 1/3 < 50% 达标线（ceil(1.5) = 2）
        progress = node_progress_for(instance)
        assert (progress["total"], progress["approved"], progress["required"], progress["reached"]) == (3, 1, 2, False)

        assert approve_task(_task(instance, 1, approver2).pk, approver2)[0]
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.APPROVED
        # 达标后剩余待办作废（不留在任何人的待办列表）
        assert instance.tasks.filter(status=TASK_PENDING).count() == 0
        assert instance.tasks.filter(status=ApprovalNodeTask.Status.CANCELLED).count() == 1

    def test_ratio_unreachable_rejects_instance(self, applicant, approver, approver2):
        """比例会签：剩余可决人数不足以达标时提前驳回（终态唯一，来源单一）。

        该分支**正常动作序列不可达**（驳回即终止整单、减签同时降低 total、转交一出一进
        总数不变），只有外部写库 / 数据修复留下的「已判驳回的行 + 在途实例」才会命中；
        保留它是为了让这类脏数据收敛到终态，而不是永久挂在 PENDING。用例即按数据修复
        场景构造，固化「提前驳回 = 终态 REJECTED + 原因可读」的行为。
        """
        flow = make_flow(
            "st_ratio_unreachable",
            [{"name": "比例会签", "approve_type": ApprovalFlowNode.ApproveType.RATIO, "approve_ratio": 100}],
        )
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        # 造脏数据：一条已判驳回的行留在 PENDING 实例上（合法路径驳回即终止整单）
        ApprovalNodeTask.objects.filter(instance=instance, assignee=approver2).update(
            status=ApprovalNodeTask.Status.REJECTED
        )
        assert approve_task(_task(instance, 1, approver).pk, approver)[0]
        instance.refresh_from_db()
        assert instance.status == ApprovalInstance.Status.REJECTED
        assert instance.reason == str(_gettext("Approval ratio cannot be reached, the application is rejected"))

    def test_return_seq_round_starts_from_zero(self, applicant, approver, approver2, approver3, outsider):
        """退回的轮次口径：依次会签旧行标记历史轮次，重开从序号 0 起、只重开首位候选人。"""
        flow = make_flow(
            "st_return_seq",
            [
                {
                    "name": "依次",
                    "order": 1,
                    "approve_type": ApprovalFlowNode.ApproveType.SEQ,
                    "assignee_type": ApprovalFlowNode.AssigneeType.USER,
                    "assignee_value": "st_approver1,st_approver2,st_approver3",
                },
                _user_node("终审", 2, "st_outsider"),
            ],
        )
        instance, _error = create_instance(flow=flow, applicant=applicant, title="x", form_data={})
        for user in (approver, approver2, approver3):
            assert approve_task(_task(instance, 1, user).pk, user)[0]
        instance.refresh_from_db()
        assert instance.current_node.order == 2

        ok, detail = return_instance(instance, outsider, "重新审批")
        assert ok, detail
        instance.refresh_from_db()
        assert instance.current_node.order == 1
        node1_tasks = instance.tasks.filter(node_order=1)
        assert node1_tasks.count() == 4  # 上一轮 3 行 + 本轮 1 行
        assert node1_tasks.filter(is_history=True).count() == 3
        reopened = node1_tasks.get(status=TASK_PENDING)
        assert reopened.assignee_id == approver.pk
        assert reopened.sequence == 0 and reopened.is_history is False
        # 本轮继续按序号推进（不继承上一轮的最大序号，否则会跳过候选人）
        assert approve_task(reopened.pk, approver)[0]
        assert _task(instance, 1, approver2).sequence == 1


# ---------------------------------------------------------------- 轻量审批固定件


class DummyViewSet(ViewSet):
    """审批拦截测试对象（与既有套件同构：绕开菜单权限矩阵，只测状态机）。"""

    permission_classes = [AllowAny]

    @ApprovalRequired()
    def destroy(self, request, pk=None):
        """测试对象

        审批拦截的最小业务端点。
        """
        return ApiResponse(data={"executed": True, "pk": pk})


def _enable_flattened_interception():
    """开启拦截且审批人回退「全部超管」（扁平单口径）。"""
    SysConfig.set_value("APPROVAL_REQUIRED_PATHS", [r"^/api/test/"])
    SysConfig.set_value("APPROVAL_APPROVER_ROLES", [])
    SysConfig.set_value("APPROVAL_APPROVER_PERMS", [])


def _request(user, path="/api/test/1", data=None):
    factory = APIRequestFactory()
    request = factory.delete(path, data if data is not None else {}, format="json")
    force_authenticate(request, user=user)
    return request


def _drf_request(user, path="/api/test/1", data=None):
    """服务层消费令牌取 ``request.user``：必须用 DRF Request 包一层。"""
    return DRFRequest(_request(user, path, data), parsers=[JSONParser()])


def _make_single_level_rule(usernames, approve_type):
    """单级多人规则（会签/或签语义在同级内生效）。"""
    rule = ApprovalRule.objects.create(
        name="状态机单级规则", path_patterns=[r"^/api/test/"], methods=[], priority=0, is_active=True
    )
    ApprovalRuleLevel.objects.create(
        rule=rule,
        name="会签级",
        order=1,
        approve_type=approve_type,
        assignee_type=ApprovalRuleLevel.AssigneeType.USER,
        assignee_value=",".join(usernames),
    )
    return rule


def _submit(user, path="/api/test/1", data=None):
    """走真实拦截链路建单，返回 412 响应。"""
    request = _request(user, path, data)
    response = DummyViewSet.as_view({"delete": "destroy"})(request, pk="1")
    assert response.status_code == 412, response.data
    return response


def _make_rule(usernames, approve_types=None, path_patterns=None):
    rule = ApprovalRule.objects.create(
        name="状态机规则", path_patterns=path_patterns or [r"^/api/test/"], methods=[], priority=0, is_active=True
    )
    for index, username in enumerate(usernames, start=1):
        ApprovalRuleLevel.objects.create(
            rule=rule,
            name=f"第{index}级",
            order=index,
            approve_type=(approve_types or {}).get(index, ApprovalRuleLevel.ApproveType.OR),
            assignee_type=ApprovalRuleLevel.AssigneeType.USER,
            assignee_value=username,
        )
    return rule


# ---------------------------------------------------------------- 轻量审批：合法迁移


class TestLightApprovalLegalTransitions:
    def test_flat_approve_then_consume_once(self, superuser, normal_user):
        """PENDING → APPROVED：通过后携令牌重发放行一次，二次使用即 403。"""
        _enable_flattened_interception()
        response = _submit(normal_user)
        approval = ApprovalRequest.objects.get(pk=response.data["data"]["approval_id"])
        assert approval.status == REQ_PENDING

        ok, detail = approve_request(approval, superuser)
        assert ok, detail
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.APPROVED
        assert approval.expired_at is not None  # 令牌有效期随通过落库

        request = _drf_request(normal_user)
        assert consume_approval(request, approval.pk) is None  # 放行
        approval.refresh_from_db()
        assert approval.consume_time is not None
        blocked = consume_approval(_drf_request(normal_user), approval.pk)
        assert blocked is not None and blocked.status_code == 403
        assert blocked.data["detail"] == str(_gettext("The approval token has already been used"))

    def test_flat_reject_and_cancel(self, superuser, normal_user):
        """PENDING → REJECTED / CANCELLED：各自落终态，令牌不可再消费。"""
        _enable_flattened_interception()
        rejected = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        ok, detail = reject_request(rejected, superuser, "不同意")
        assert ok, detail
        rejected.refresh_from_db()
        assert rejected.status == ApprovalRequest.Status.REJECTED
        assert rejected.reason == "不同意"

        cancelled = ApprovalRequest.objects.get(pk=_submit(normal_user, path="/api/test/2").data["data"]["approval_id"])
        ok, detail = cancel_request(cancelled, normal_user)
        assert ok, detail
        cancelled.refresh_from_db()
        assert cancelled.status == ApprovalRequest.Status.CANCELLED

    def test_chain_levels_advance_then_finalize(self, normal_user, superuser):
        """PENDING → PENDING（换级）→ APPROVED：末级通过才落整单终态与令牌有效期。"""
        _enable_flattened_interception()
        _make_rule([superuser.username, "st_lvl2"])
        second = UserInfo.objects.create_user(username="st_lvl2", password="Test@123456")
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        assert approval.current_level == 1

        ok, detail = approve_request(approval, superuser)
        assert ok, detail
        approval.refresh_from_db()
        assert approval.status == REQ_PENDING  # 中间级：整单仍在途
        assert approval.current_level == 2
        assert list(approval.current_assignees.values_list("pk", flat=True)) == [second.pk]
        assert approval.steps.get(order=1).status == ApprovalRequestStep.Status.APPROVED

        ok, detail = approve_request(approval, second)
        assert ok, detail
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.APPROVED
        assert approval.current_level == 0
        assert approval.expired_at is not None

    def test_chain_and_level_records_then_waits(self, normal_user):
        """会签级：逐人留痕，未齐票保持 PENDING（当前级不变）。"""
        _enable_flattened_interception()
        first = UserInfo.objects.create_user(username="st_and1", password="Test@123456")
        second = UserInfo.objects.create_user(username="st_and2", password="Test@123456")
        _make_single_level_rule([first.username, second.username], ApprovalRuleLevel.ApproveType.AND)
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        step = approval.steps.get(order=1)

        ok, detail = approve_request(approval, first)
        assert ok
        assert detail == str(
            _gettext("Your approval has been recorded, waiting for other approvers ({done}/{total})")
        ).format(done=1, total=2)
        approval.refresh_from_db()
        step.refresh_from_db()
        assert approval.status == REQ_PENDING and approval.current_level == 1
        assert step.status == ApprovalRequestStep.Status.PENDING

        assert approve_request(approval, second)[0]
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.APPROVED


# ---------------------------------------------------------------- 轻量审批：非法迁移


class TestLightApprovalIllegalTransitions:
    def test_approve_and_reject_require_pending(self, superuser, normal_user):
        """实例不在途：通过 / 驳回均被拒（终态不可回退）。"""
        _enable_flattened_interception()
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        assert approve_request(approval, superuser)[0]
        ok, detail = approve_request(approval, superuser)
        assert not ok
        assert detail == str(_gettext("Only pending requests can be approved"))
        ok, detail = reject_request(approval, superuser, "改主意")
        assert not ok
        assert detail == str(_gettext("Only pending requests can be rejected"))
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.APPROVED

    def test_cancel_requires_applicant_and_pending(self, superuser, normal_user):
        """撤回：仅申请人本人、仅 PENDING。"""
        _enable_flattened_interception()
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        ok, detail = cancel_request(approval, superuser)
        assert not ok
        assert detail == str(_gettext("Only the applicant can cancel the request"))
        assert cancel_request(approval, normal_user)[0]
        ok, detail = cancel_request(approval, normal_user)
        assert not ok
        assert detail == str(_gettext("Only pending requests can be cancelled"))

    def test_reject_requires_reason_at_service_layer(self, superuser, normal_user):
        """驳回原因必填（服务层）：空白同样拒绝、单保持 PENDING，落库原因去首尾空白。"""
        _enable_flattened_interception()
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        for blank in ("", "   ", "\n\t", None):
            ok, detail = reject_request(approval, superuser, blank)
            assert not ok
            assert str(detail) == str(_gettext("Rejection reason is required"))
        approval.refresh_from_db()
        assert approval.status == REQ_PENDING
        assert not approval.reason

        ok, detail = reject_request(approval, superuser, "  资料不全  ")
        assert ok, detail
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.REJECTED
        assert approval.reason == "资料不全"  # 与视图层同口径去空白

    def test_chain_reject_requires_reason_before_level_checks(self, normal_user):
        """多级链同样先校验原因：空白原因不会走到级次判定，级次保持不变。"""
        _enable_flattened_interception()
        first = UserInfo.objects.create_user(username="st_reason_lvl", password="Test@123456")
        _make_rule([first.username])
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        ok, detail = reject_request(approval, first, "   ")
        assert not ok
        assert str(detail) == str(_gettext("Rejection reason is required"))
        approval.refresh_from_db()
        assert approval.status == REQ_PENDING
        assert approval.current_level == 1
        assert approval.steps.get(order=1).status == ApprovalRequestStep.Status.PENDING

    def test_self_approval_and_permission_denied(self, superuser, normal_user):
        """自审拦截优先于权限判定；无审批权限者一律 Permission denied。"""
        _enable_flattened_interception()
        mine = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        ok, detail = approve_request(mine, normal_user)
        assert not ok
        assert detail == str(_gettext("The applicant cannot approve their own request"))

        # 他人单 + 非审批人（APPROVAL_APPROVER_ROLES 空 → 仅超管）
        other = UserInfo.objects.create_user(username="st_other", password="Test@123456")
        approval = ApprovalRequest.objects.get(pk=_submit(other).data["data"]["approval_id"])
        ok, detail = approve_request(approval, normal_user)
        assert not ok
        assert detail == str(_gettext("Permission denied"))

    def test_chain_wrong_level_and_duplicate_action(self, normal_user):
        """多级链：越级被拒；会签重复动作被拒（同一人同一级只记一次）。"""
        _enable_flattened_interception()
        first = UserInfo.objects.create_user(username="st_lvl_a", password="Test@123456")
        second = UserInfo.objects.create_user(username="st_lvl_b", password="Test@123456")
        third = UserInfo.objects.create_user(username="st_lvl_c", password="Test@123456")
        rule = ApprovalRule.objects.create(
            name="状态机三级规则", path_patterns=[r"^/api/test/"], methods=[], priority=0, is_active=True
        )
        ApprovalRuleLevel.objects.create(
            rule=rule,
            name="一级",
            order=1,
            assignee_type=ApprovalRuleLevel.AssigneeType.USER,
            assignee_value=first.username,
        )
        ApprovalRuleLevel.objects.create(
            rule=rule,
            name="二级会签",
            order=2,
            approve_type=ApprovalRuleLevel.ApproveType.AND,
            assignee_type=ApprovalRuleLevel.AssigneeType.USER,
            assignee_value=f"{second.username},{third.username}",
        )
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        ok, detail = approve_request(approval, third)  # 第 3 级用户越级
        assert not ok
        assert detail == str(_gettext("You are not the approver of the current level"))

        assert approve_request(approval, first)[0]  # 第 1 级通过 → 第 2 级（会签）
        ok, detail = approve_request(approval, second)
        assert ok  # 会签首票：记录并等待
        ok, detail = approve_request(approval, second)
        assert not ok
        assert detail == str(_gettext("You have already handled the current level"))
        step = approval.steps.get(order=2)
        assert step.actions.count() == 1
        assert ApprovalRequestStepAction.objects.filter(step=step).count() == 1

    def test_consume_rejects_foreign_and_pending_token(self, superuser, normal_user):
        """令牌：非属主 / 在途单一律 403，不得放行。"""
        _enable_flattened_interception()
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        pending = consume_approval(_drf_request(superuser), approval.pk)
        assert pending is not None and pending.status_code == 403

        assert approve_request(approval, superuser)[0]
        foreign = consume_approval(_drf_request(superuser), approval.pk)
        assert foreign is not None and foreign.status_code == 403
        assert foreign.data["detail"] == str(_gettext("The approval token does not belong to the current user"))


# ---------------------------------------------------------------- 轻量审批：不变量


class TestLightApprovalInvariants:
    def test_chain_reject_cancels_remaining_levels(self, normal_user, superuser):
        """驳回即终止：当前级 REJECTED、其余在途级 CANCELLED、当前级投影清零。"""
        _enable_flattened_interception()
        _make_rule([superuser.username, "st_never"])
        UserInfo.objects.create_user(username="st_never", password="Test@123456")
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])

        ok, detail = reject_request(approval, superuser, "不合规")
        assert ok, detail
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.REJECTED
        assert approval.current_level == 0
        assert approval.current_assignees.count() == 0
        statuses = dict(approval.steps.values_list("order", "status"))
        assert statuses[1] == ApprovalRequestStep.Status.REJECTED
        assert statuses[2] == ApprovalRequestStep.Status.CANCELLED

    def test_expired_request_clears_projection_and_blocks_actions(self, normal_user, superuser):
        """过期：在途级作废、投影清零，之后任何审批动作都被拒。"""
        _enable_flattened_interception()
        _make_rule([superuser.username, "st_expire2"])
        UserInfo.objects.create_user(username="st_expire2", password="Test@123456")
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        ApprovalRequest.objects.filter(pk=approval.pk).update(created_time=timezone.now() - datetime.timedelta(days=30))

        assert expire_pending_approvals(pending_days=3) == 1
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.EXPIRED
        assert approval.current_level == 0
        assert approval.current_assignees.count() == 0
        assert approval.steps.filter(status=ApprovalRequestStep.Status.PENDING).count() == 0
        assert not approve_request(approval, superuser)[0]

    def test_expired_token_cannot_be_consumed(self, superuser, normal_user):
        """令牌有效期：过期后消费被拒并把单置 EXPIRED（不可再被放行）。"""
        _enable_flattened_interception()
        approval = ApprovalRequest.objects.get(pk=_submit(normal_user).data["data"]["approval_id"])
        assert approve_request(approval, superuser)[0]
        ApprovalRequest.objects.filter(pk=approval.pk).update(expired_at=timezone.now() - datetime.timedelta(minutes=1))
        blocked = consume_approval(_drf_request(normal_user), approval.pk)
        assert blocked is not None and blocked.status_code == 403
        approval.refresh_from_db()
        assert approval.status == ApprovalRequest.Status.EXPIRED
        assert approval.consume_time is None  # 过期不消费
