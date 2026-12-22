# -*- coding: utf-8 -*-
"""演示数据命令族（seed_demo_all / seed_demo_clean / seed_demo_content）守护。

覆盖四件事：
1. 内容命令幂等（重复执行不重复）且 --clean-only 彻底清理；
2. 一键加载 → 一键卸载往返后演示数据清零（组织 / 审批 / 请假 / 内容 / 用户）；
3. 卸载会回滚对内置种子的改写（流程节点审批人 + 演示部门负责人 + 演示版本快照）；
4. seed_demo_users --clean-only 只清理批量演示用户，不误删命令专用账号。
"""

import pytest
from django.core.management import call_command

from ai.models.ai import AiKnowledgeDocument
from approval.models import Leave
from approval.models.approval import (
    ApprovalDelegation,
    ApprovalFlow,
    ApprovalFlowNode,
    ApprovalFlowVersion,
    ApprovalInstance,
    ApprovalRequest,
)
from dataset.models import DynamicForm, DynamicFormSubmission
from demo_seed.management.commands.seed_demo_flows import INSTANCE_PKS as FLOW_INSTANCE_PKS
from demo_seed.management.commands.seed_demo_leave import LEAVE_PKS
from demo_seed.management.commands.seed_demo_org import GRANT_MODELS
from file.models import UploadFile
from identity.models import DeptInfo, UserInfo
from identity.models.token import ApiApplication
from message.models import ChatMessage
from notifications.models import MessageContent
from system.models import Menu, MenuMeta, ModelLabelField
from system.services.seeding import read_model_rows
from task.models.webhook import WebhookDelivery, WebhookSubscription

pytestmark = pytest.mark.django_db

PAGE_PATHS = [
    "/form-collection/my/index",
    "/approval/instance/index",
    "/approval/index",
    "/user/notice/index",
    "/approval/leave/index",
]


#: 种子文件 → 模型 label（按应用分层，读取走聚合入口并包含示例层）
SEED_MODELS = {
    "approvalflow.json": "approval.approvalflow",
    "approvalflownode.json": "approval.approvalflownode",
    "dynamicform.json": "dataset.dynamicform",
}


def _load_seed(name):
    return read_model_rows(SEED_MODELS[name], include_sample=True)


@pytest.fixture
def admin(db):
    return UserInfo.objects.create_superuser("xadmin", "xadmin@test.local", "TestPwd123!")


@pytest.fixture
def menus(db):
    for path in PAGE_PATHS:
        meta = MenuMeta.objects.create(title=path)
        page = Menu.objects.create(name=path, path=path, menu_type=Menu.MenuChoices.MENU, meta=meta)
        Menu.objects.create(
            name=f"perm{path}",
            path=f"api{path}$",
            menu_type=Menu.MenuChoices.PERMISSION,
            parent=page,
            method="GET",
            meta=MenuMeta.objects.create(title=f"perm{path}"),
        )


@pytest.fixture
def field_trees(db):
    for model_name in GRANT_MODELS:
        root = ModelLabelField.objects.create(name=model_name, label=model_name, field_type=0)
        ModelLabelField.objects.create(name="id", label="ID", parent=root, field_type=1)


@pytest.fixture
def builtin_flows(db):
    """按真实种子建内置流程与节点（demo_leave / leave / demo_expense 等）。"""
    flows = {}
    for row in _load_seed("approvalflow.json"):
        fields = row["fields"]
        flows[row["pk"]] = ApprovalFlow.objects.create(
            pk=row["pk"],
            code=fields["code"],
            name=fields["name"],
            form_schema=fields.get("form_schema") or [],
            version=fields.get("version", 1),
            is_active=fields.get("is_active", True),
        )
    for row in _load_seed("approvalflownode.json"):
        fields = row["fields"]
        ApprovalFlowNode.objects.create(
            pk=row["pk"],
            flow_id=fields["flow"],
            name=fields["name"],
            order=fields["order"],
            approve_type=fields.get("approve_type", "OR"),
            approve_ratio=fields.get("approve_ratio", 100),
            assignee_type=fields.get("assignee_type", "role"),
            assignee_value=fields.get("assignee_value") or "",
            condition=fields.get("condition") or {},
            routes=fields.get("routes") or [],
            layout=fields.get("layout") or {},
            timeout_hours=fields.get("timeout_hours", 0),
        )
    return flows


@pytest.fixture
def demo_forms(db):
    """按 loadjson 真实种子建示例表单定义（demo flows 的提交数据依赖）。"""
    for row in _load_seed("dynamicform.json"):
        fields = row["fields"]
        DynamicForm.objects.create(
            pk=row["pk"],
            name=fields["name"],
            schema=fields["schema"],
            is_active=fields.get("is_active", True),
            approval_required=fields.get("approval_required", False),
        )


# ---------------------------------------------------------------- 内容命令


def test_content_seed_is_idempotent_and_clean_removes(admin):
    call_command("seed_demo_content")

    assert MessageContent.objects.filter(title__startswith="演示：").count() == 2
    assert ChatMessage.objects.filter(client_msg_id__startswith="demo-content-").count() == 2
    assert AiKnowledgeDocument.objects.filter(title__startswith="演示-").count() == 2
    assert UploadFile.all_objects.filter(filename__startswith="演示-").count() == 2
    assert WebhookSubscription.objects.filter(name="演示-审批事件订阅").count() == 1
    assert WebhookDelivery.objects.count() == 2
    assert ApiApplication.objects.filter(name="演示-开放平台应用").count() == 1

    # 幂等：重复执行不产生重复数据
    call_command("seed_demo_content")
    assert MessageContent.objects.filter(title__startswith="演示：").count() == 2
    assert ChatMessage.objects.filter(client_msg_id__startswith="demo-content-").count() == 2
    assert AiKnowledgeDocument.objects.filter(title__startswith="演示-").count() == 2
    assert UploadFile.all_objects.filter(filename__startswith="演示-").count() == 2
    assert ApiApplication.objects.filter(name="演示-开放平台应用").count() == 1

    call_command("seed_demo_content", clean_only=True)
    assert MessageContent.objects.filter(title__startswith="演示：").count() == 0
    assert ChatMessage.objects.filter(client_msg_id__startswith="demo-content-").count() == 0
    assert AiKnowledgeDocument.objects.filter(title__startswith="演示-").count() == 0
    assert UploadFile.all_objects.filter(filename__startswith="演示-").count() == 0
    assert WebhookSubscription.objects.filter(name="演示-审批事件订阅").count() == 0
    assert WebhookDelivery.objects.count() == 0
    assert ApiApplication.objects.filter(name="演示-开放平台应用").count() == 0


def test_content_seed_without_superuser_is_safe(db):
    """无超管（命令早退）时不创建任何数据，也不抛错。"""
    call_command("seed_demo_content")
    assert MessageContent.objects.filter(title__startswith="演示：").count() == 0


def test_content_seed_restores_soft_deleted_notice(admin):
    """公告判重绕过软删：回收站里的演示公告复活复用，不再重复插一条同名公告。"""
    from demo_seed.management.commands.seed_demo_content import NOTICE_PLAN

    call_command("seed_demo_content")
    title = f"演示：{NOTICE_PLAN[0][0]}"
    notice = MessageContent.objects.get(title=title)
    notice.delete()
    assert not MessageContent.objects.filter(title=title).exists()

    call_command("seed_demo_content")

    revived = MessageContent.all_objects.get(title=title)
    assert revived.pk == notice.pk, "软删的演示公告应复活原行，而不是新建"
    assert revived.deleted_at is None
    assert MessageContent.all_objects.filter(title=title).count() == 1


def test_expired_approval_request_has_consistent_fields(db):
    """EXPIRED 演示审批单：审批人 / 通过时间 / 过期时间与状态自洽（无空字段）。"""
    from demo_seed.management.commands._seed_demo_flows_data import REQUEST_PKS

    call_command("seed_demo_flows")

    expired = ApprovalRequest.objects.get(pk=REQUEST_PKS[4])
    assert expired.status == ApprovalRequest.Status.EXPIRED
    assert expired.approver_id is not None
    assert expired.approved_at is not None
    assert expired.expired_at is not None
    assert expired.expired_at > expired.approved_at
    # 令牌过期 = 未消费：consume_time 必须为空，否则语义变成「已执行」
    assert expired.consume_time is None


def test_content_seed_restores_missing_delivery_row(admin):
    """投递审计缺一条时按 pk 补齐，不得因另一条已存在而撞主键。"""
    from demo_seed.management.commands.seed_demo_content import DELIVERY_PKS

    call_command("seed_demo_content")
    WebhookDelivery.objects.filter(pk=DELIVERY_PKS[0]).delete()

    call_command("seed_demo_content")

    assert WebhookDelivery.objects.filter(pk__in=DELIVERY_PKS).count() == len(DELIVERY_PKS)


# ---------------------------------------------------------------- 一键加载 / 卸载


def test_all_and_clean_roundtrip(admin, menus, field_trees, builtin_flows, demo_forms):
    call_command("seed_demo_all", skip_users=True)

    # 组织 + 内容 + 审批实例 + 请假全部就位
    assert DeptInfo.objects.filter(code__in=["demo_rd", "demo_fin"]).count() == 2
    assert UserInfo.objects.filter(username="demo_lead").exists()
    # 5 条演示实例须全部建成：form_data 必须与流程当前 form_schema 的必填字段对齐，
    # 任一流程字段契约漂移都会在此暴露（曾有报销实例因缺「报销事由」被静默跳过）
    assert ApprovalInstance.objects.filter(pk__in=FLOW_INSTANCE_PKS).count() == len(FLOW_INSTANCE_PKS)
    assert (
        ApprovalRequest.objects.filter(pk__in=[f"6eed0002-0000-4000-8000-00000000000{i}" for i in range(1, 6)]).count()
        == 5
    )
    assert Leave.objects.filter(pk__in=LEAVE_PKS).count() == 4
    assert DynamicFormSubmission.objects.count() >= 2
    assert MessageContent.objects.filter(title__startswith="演示：").count() == 2
    assert UserInfo.objects.filter(username="demo_flow_lily").exists()

    # 演示账号必须可登录：演示在途单需要本人处理/撤回（不可登录账号会让演示单永久卡死）
    lily = UserInfo.objects.get(username="demo_flow_lily")
    chen = UserInfo.objects.get(username="demo_flow_chen")
    assert lily.has_usable_password()
    assert chen.has_usable_password()

    # 演示委托的委托人必须是演示账号：超管作委托人会让超管在所有流程的待办被整体转走
    delegation = ApprovalDelegation.objects.get(pk="6eed0009-0000-4000-8000-000000000001")
    assert delegation.delegator_id == lily.pk
    assert delegation.delegate_id == chen.pk

    # 内置流程节点已被演示改写（uid 含 demo_flow_ 标记）
    node = ApprovalFlowNode.objects.filter(flow__code="demo_leave").first()
    assert "demo_flow_" in node.assignee_value

    call_command("seed_demo_clean")

    # 业务数据清零
    assert ApprovalInstance.objects.filter(pk__in=FLOW_INSTANCE_PKS).count() == 0
    assert Leave.objects.filter(pk__in=LEAVE_PKS).count() == 0
    assert MessageContent.objects.filter(title__startswith="演示：").count() == 0
    assert DeptInfo.objects.filter(code__in=["demo_rd", "demo_fin"]).count() == 0
    assert AiKnowledgeDocument.objects.filter(title__startswith="演示-").count() == 0

    # 回滚：定义还原成种子形态——种子行复活（审批人恢复种子值）、演示落的新行退役、
    # 演示版本快照清空、版本号回落
    assert ApprovalFlowVersion.objects.filter(remark="演示审批人配置").count() == 0
    assert ApprovalFlowVersion.objects.filter(remark="场景模板").count() == 0
    assert ApprovalFlowNode.all_objects.filter(pk=node.pk, version_to__isnull=True).exists() is False
    restored_node = ApprovalFlowNode.objects.filter(flow__code="demo_leave").order_by("order").first()
    assert restored_node is not None
    assert restored_node.assignee_value == "xadmin,isummer"
    flow = ApprovalFlow.objects.get(code="demo_leave")
    assert flow.version == 1

    # 回滚：演示部门负责人恢复种子值（None）
    demo_dept = DeptInfo.objects.filter(code="demo").first()
    if demo_dept is not None:
        assert demo_dept.leader_id is None

    # 演示用户清零（硬删或降级软删都不可再查询到活跃行）
    assert UserInfo.all_objects.filter(username__startswith="demo_").count() == 0


# ---------------------------------------------------------------- 用户清理口径


def test_users_clean_only_keeps_command_scoped_accounts(db):
    UserInfo.objects.create_user("demo_0001", password=None, nickname="批量演示用户")
    UserInfo.objects.create_user("demo_flow_lily", password=None, nickname="演示申请人")

    call_command("seed_demo_users", clean_only=True)

    assert not UserInfo.all_objects.filter(username="demo_0001").exists()
    assert UserInfo.all_objects.filter(username="demo_flow_lily").exists()


def test_clean_removes_batch_users_before_demo_depts(db):
    """批量演示用户挂在示例部门下时（UserInfo.dept PROTECT），卸载不得被外键拦截。"""
    call_command("seed_demo_org")
    call_command("seed_demo_users", count=4)
    batch_users = UserInfo.objects.filter(username__regex=r"^demo_[0-9]+$")
    assert batch_users.filter(dept__code__in=["demo_rd", "demo_fin"]).exists()

    call_command("seed_demo_clean")

    assert not UserInfo.all_objects.filter(username__regex=r"^demo_[0-9]+$").exists()
    assert not DeptInfo.objects.filter(code__in=["demo_rd", "demo_fin"]).exists()


def test_users_seed_revives_soft_deleted_batch_user(db):
    """回收站里的批量演示用户仍占 username 唯一约束：重跑要复活复用而不是重建。"""
    call_command("seed_demo_users", count=2)
    UserInfo.objects.filter(username="demo_0001").delete()
    assert UserInfo.all_objects.filter(username="demo_0001", deleted_at__isnull=False).exists()

    call_command("seed_demo_users", count=2)

    revived = UserInfo.all_objects.get(username="demo_0001")
    assert revived.deleted_at is None
    assert UserInfo.all_objects.filter(username__regex=r"^demo_[0-9]+$").count() == 2


def test_flows_seed_refills_missing_fixed_rows(admin, menus, field_trees, builtin_flows, demo_forms):
    """中断 / 手工删除留下的缺口（固定 pk）重跑补齐，而不是整体跳过。"""
    from demo_seed.management.commands._seed_demo_flows_data import REQUEST_PKS

    call_command("seed_demo_all", skip_users=True)
    ApprovalInstance.objects.filter(pk=FLOW_INSTANCE_PKS[0]).delete()
    ApprovalRequest.objects.filter(pk=REQUEST_PKS[0]).delete()

    call_command("seed_demo_flows")

    assert ApprovalInstance.objects.filter(pk=FLOW_INSTANCE_PKS[0]).exists()
    assert ApprovalRequest.objects.filter(pk=REQUEST_PKS[0]).exists()


def test_leave_seed_refills_missing_fixed_rows(db):
    """中断 / 手工删除留下的缺口（固定 pk 请假单）重跑补齐。"""
    call_command("seed_demo_leave")
    assert Leave.objects.filter(pk__in=LEAVE_PKS).count() == len(LEAVE_PKS)

    Leave.objects.filter(pk=LEAVE_PKS[0]).delete()
    call_command("seed_demo_leave")

    assert Leave.objects.filter(pk__in=LEAVE_PKS).count() == len(LEAVE_PKS)


# ---------------------------------------------------------------- 组织 / 请假演示账号


def test_org_seed_revives_soft_deleted_demo_user(db):
    """回收站里的示例账号（软删行仍占 username 唯一约束）复用并复活，不撞约束。"""
    from django.utils import timezone

    from demo_seed.management.commands.seed_demo_org import USERS

    username = USERS[0][0]
    call_command("seed_demo_org")
    UserInfo.all_objects.filter(username=username).update(deleted_at=timezone.now())
    assert not UserInfo.objects.filter(username=username).exists()

    call_command("seed_demo_org")

    revived = UserInfo.all_objects.get(username=username)
    assert revived.deleted_at is None
    assert revived.is_active


def test_leave_seed_makes_demo_users_loginable(db):
    """单独执行 seed_demo_leave 也建可登录演示账号：在途请假单需本人处理。"""
    call_command("seed_demo_leave")

    for username in ("demo_flow_lily", "demo_flow_chen"):
        assert UserInfo.objects.get(username=username).has_usable_password()
