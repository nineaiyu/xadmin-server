#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""开箱模板：示例组织 + 预置角色（四层权限）+ 场景模板（请假 / 报销 / 入职登记）。

新装系统默认只有一个超管，审批类功能因缺少「组织 / 角色 / 字段权限 / 数据权限」
四层配置而跑不起来。本命令一次性建齐这些依赖，让管理员在几分钟内跑通第一单：

- 组织：研发部（含主管）+ 财务部，三个示例账号（主管 / 员工 / 财务）；
- 角色：示例-员工、示例-主管（菜单授权 + 权限点 + 字段权限 + 数据权限）；
- 场景：报销审批流程、入职登记表（绑定审批流程，演示表单与流程引擎的联动）。

用法：``python manage.py seed_demo_org [--reset] [--password xxx]``。
``--reset`` 会先清理本命令创建的示例数据（按 demo_ 前缀与固定编码）再重建；
重复执行按编码/用户名幂等更新，不产生重复数据。
"""

from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from approval.models.approval import ApprovalFlow, ApprovalFlowNode
from approval.services.approval_flow.versioning import apply_definition
from dataset.models import DynamicForm
from identity.models import DeptInfo, UserInfo, UserRole
from system.models import DataPermission, FieldPermission, Menu, ModelLabelField
from system.services.seeding import read_model_rows

DEFAULT_PASSWORD = "Demo@2026!"
#: 场景模板落版本快照的备注（seed_demo_clean 依赖同名字面量做回滚清理）
TEMPLATE_VERSION_REMARK = "场景模板"


def _template_applied(flow: Any, specs: Any) -> bool:
    """场景模板是否已应用（幂等判据）：按 (order, name, assignee_type, condition) 比对。

    ``assignee_value`` 不参与比对：内置流程的审批人由 seed_demo_flows 重绑为演示
    用户（写在该命令的版本快照里），参与比对会让两条命令互相回写、空转版本号。
    """
    current = [
        (node.order, node.name, node.assignee_type, node.condition or {}) for node in flow.nodes.order_by("order")
    ]
    desired = [(int(spec["order"]), spec["name"], spec["assignee_type"], spec.get("condition") or {}) for spec in specs]
    return current == desired


def _builtin_flow_pks() -> set[Any]:
    """内置种子（``approval/seeds/approvalflow.json`` 及各层）里的固定主键集合。

    这些行由 load_init_json 维护，reset 不得删除（原因见 _clean 注释）。
    """

    return {row["pk"] for row in read_model_rows("approval.approvalflow", include_sample=True)}


# 示例组织：部门（code, 名称, 主管用户名）
DEPTS = [
    ("demo_rd", "示例-研发部", "demo_lead"),
    ("demo_fin", "示例-财务部", "demo_fin"),
]
# 示例账号（username, 昵称, 部门 code, 角色 code, 手机号）
USERS = [
    ("demo_lead", "示例-张主管（研发部主管）", "demo_rd", "demo_leader_role", "13800000011"),
    ("demo_staff", "示例-李员工（研发部员工）", "demo_rd", "demo_staff_role", "13800000012"),
    ("demo_fin", "示例-王财务（财务部审批）", "demo_fin", "demo_leader_role", "13800000013"),
]
# 预置角色的页面授权（员工：发起/填报 + AI 问答；主管：审批/待办 + AI 问答）
# AI 助手页自动带上其下全部权限点（status/ask/interpret/run/actionExecute）：
# 动作执行仍受「业务权限点双门」约束（如提交请假需要请假权限），不会越权。
# 知识库管理页（/integration/knowledge/index）仅管理员可见——问答的 RAG 走服务端，
# 不需要该页权限。
ROLE_MENUS = {
    "demo_staff_role": [
        "/form-collection/my/index",
        "/approval/instance/index",
        "/user/notice/index",
        "/approval/leave/index",
        "/integration/ai/index",
    ],
    "demo_leader_role": [
        "/approval/index",
        "/approval/instance/index",
        "/user/notice/index",
        "/integration/ai/index",
    ],
}
ROLE_NAMES = {
    "demo_staff_role": "示例-员工",
    "demo_leader_role": "示例-主管",
}
# 需要放行的模型（字段权限按模型全字段，数据权限按 value.all 全量放行）。
# 标签必须是模型真实 app_label（审批三模型定义在 approval 应用）：字段树根节点按
# label_lower 建档，标签写错会让字段树查不到根 → 字段权限被跳过；数据权限规则的
# table 也永远匹配不上（compiler 按 label_lower 匹配）→ fail-closed 空输出。
GRANT_MODELS = [
    "approval.approvalflow",
    "approval.approvalinstance",
    "approval.approvalrequest",
    "dataset.dynamicform",
    "dataset.dynamicformsubmission",
    "approval.leave",
]
# 旧版本误用 system.* 标签建出的死数据权限行：规则匹配不上任何模型，残留还会被
# _bind_users 绑到示例账号。update_or_create 按 name 建新行不会覆盖旧行，需按名清理。
LEGACY_GRANT_MODELS = ("system.approvalflow", "system.approvalrequest", "system.leave")


#: 页面授权时排除的权限点：
#: - mcp:AiMcpServers：MCP 协议端点是外部客户端接入通道，不对演示业务角色开放（面向机器凭证，
#:   与 AI 动作执行不同——后者有业务权限双门保护）；
#: - ongoing:SystemApprovalInstance：「全部在途」是管理视角（巡看/催办全部申请），
#:   仅管理员（超管或显式授权）可用，随页面授权自动下发会越权。
EXCLUDE_PERMISSION_NAMES = {"mcp:AiMcpServers", "ongoing:SystemApprovalInstance"}


def _page_menus(paths: Any) -> list[Any]:
    """按页面 path 收集菜单项：页面本身 + 其下权限点 + 上级目录。"""
    menus = []
    pages = Menu.objects.filter(path__in=paths, menu_type=Menu.MenuChoices.MENU)
    for page in pages:
        menus.append(page)
        if page.parent_id:
            menus.append(page.parent)
        menus.extend(
            Menu.objects.filter(parent=page, menu_type=Menu.MenuChoices.PERMISSION).exclude(
                name__in=EXCLUDE_PERMISSION_NAMES
            )
        )
    return list({item.pk: item for item in menus}.values())


class Command(BaseCommand):
    help = "创建开箱模板：示例组织 + 预置角色（四层权限）+ 场景模板（请假/报销/入职登记）"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--reset", action="store_true", help="先清理本命令创建的示例数据再重建")
        parser.add_argument("--clean-only", action="store_true", help="只清理，不重建（seed_demo_clean 编排调用）")
        parser.add_argument("--password", default=DEFAULT_PASSWORD, help="示例账号初始密码")

    def handle(self, *args: Any, **options: Any) -> None:
        self.password = options.get("password") or DEFAULT_PASSWORD
        if options.get("clean_only"):
            with transaction.atomic():
                self._clean()
            return
        with transaction.atomic():
            if options.get("reset"):
                self._clean()
            depts = self._ensure_org()
            roles = self._ensure_roles()
            self._ensure_grants(roles)
            self._bind_users(roles, depts)
            self._ensure_scenes()
        self.stdout.write(self.style.SUCCESS(self._summary()))

    # ---------- 清理（reset） ----------
    def _clean(self) -> None:
        # 用户为软删模型：走 all_objects 硬删，否则软删行仍持有部门外键，
        # 后续删除部门会被 UserInfo.dept 的 PROTECT 约束挡住
        UserInfo.all_objects.filter(username__in=[u[0] for u in USERS]).delete()
        DeptInfo.objects.filter(code__in=[d[0] for d in DEPTS]).delete()
        UserRole.objects.filter(code__in=list(ROLE_NAMES)).delete()
        DataPermission.objects.filter(name__startswith="示例-").delete()
        # 内置种子（approval/seeds/approvalflow.json）里的固定主键行由 load_init_json 维护，
        # reset 不得删除：删掉后按 code 重建会换主键，之后 load_init_json 导入同一 code
        # 会撞唯一约束并回滚**整次**导入（loaddata 单事务）。存在内置行时本命令
        # 通过 update_or_create 复用它（主键保持稳定）。
        ApprovalFlow.objects.filter(code__in=["demo_expense", "demo_onboarding"]).exclude(
            pk__in=_builtin_flow_pks()
        ).delete()
        DynamicForm.objects.filter(name__in=["示例-入职登记表"]).delete()
        self.stdout.write("已清理既有示例数据")

    # ---------- 组织 ----------
    def _ensure_org(self) -> dict[str, Any]:
        demo_dept = DeptInfo.objects.filter(code="demo").first()
        depts = {}
        for code, name, _leader in DEPTS:
            dept, _ = DeptInfo.objects.update_or_create(
                code=code,
                defaults={"name": name, "rank": 900, "is_active": True, "parent": demo_dept},
            )
            depts[code] = dept
        for username, nickname, dept_code, _role, phone in USERS:
            # 软删行仍占用 username 唯一约束：走 all_objects 复用并复活，
            # 否则（回收站里的示例账号）重建会直接撞约束失败
            user = UserInfo.all_objects.filter(username=username).first()
            if user is None:
                user = UserInfo(
                    username=username,
                    nickname=nickname,
                    dept=depts[dept_code],
                    is_active=True,
                    phone=phone,
                    email=f"{username}@demo.local",
                )
            else:
                user.nickname = nickname
                user.dept = depts[dept_code]
                user.is_active = True
                user.deleted_at = None
            user.set_password(self.password)
            user.save()
        # 部门主管：研发部主管 demo_lead、财务部 demo_fin
        for code, _name, leader_username in DEPTS:
            leader = UserInfo.objects.filter(username=leader_username).first()
            if leader:
                dept = depts[code]
                if dept.leader_id != leader.pk:
                    dept.leader = leader
                    dept.save(update_fields=["leader", "updated_time"])
        return depts

    # ---------- 角色 ----------
    def _ensure_roles(self) -> dict[str, Any]:
        roles = {}
        for code, name in ROLE_NAMES.items():
            role, _ = UserRole.objects.update_or_create(
                code=code, defaults={"name": name, "is_active": True, "description": "开箱模板预置角色"}
            )
            role.menu.set(_page_menus(ROLE_MENUS[code]))
            roles[code] = role
        return roles

    # ---------- 字段权限 + 数据权限 ----------
    def _ensure_grants(self, roles: dict[str, Any]) -> None:
        # 字段权限：角色 × 接口菜单 → 模型全字段（未配置时序列化字段被整体裁剪）
        model_fields = {}
        for model_name in GRANT_MODELS:
            root = ModelLabelField.objects.filter(name=model_name, parent__isnull=True).first()
            if root is None:
                self.stdout.write(self.style.WARNING(f"跳过字段权限：模型 {model_name} 尚未同步字段树"))
                continue
            model_fields[model_name] = list(ModelLabelField.objects.filter(parent=root))

        all_fields = [field for fields in model_fields.values() for field in fields]
        for code, role in roles.items():
            for menu in _page_menus(ROLE_MENUS[code]):
                # 目录节点不承载字段权限（请求按接口菜单匹配）
                if menu.menu_type == Menu.MenuChoices.DIRECTORY:
                    continue
                permission, _ = FieldPermission.objects.get_or_create(role=role, menu=menu)
                permission.field.set(all_fields)

        # 数据权限：全量放行规则（fail-closed：无授权则列表为空）
        # DataPermission 已软删（回收站可恢复）：name 唯一约束不受 deleted_at 影响，
        # 旧数据须走 all_objects 复用/复活；死规则（LEGACY）物理清除。
        for row in DataPermission.all_objects.filter(name__in=[f"示例-{name}" for name in LEGACY_GRANT_MODELS]):
            row.hard_delete()
        for model_name in GRANT_MODELS:
            name = f"示例-{model_name}"
            perm = DataPermission.all_objects.filter(name=name).first()
            if perm is None:
                perm = DataPermission(name=name)
            perm.is_active = True
            perm.rules = [
                {
                    "table": model_name,
                    "field": "id",
                    "type": "value.all",
                    "match": "all",
                    "value": "",
                    "exclude": False,
                }
            ]
            perm.deleted_at = None
            perm.save()

    def _bind_users(self, roles: dict[str, Any], depts: dict[str, Any]) -> None:
        rules = list(DataPermission.objects.filter(name__startswith="示例-"))
        for username, _nickname, _dept_code, role_code, _phone in USERS:
            user = UserInfo.objects.filter(username=username).first()
            if not user:
                continue
            user.roles.set([roles[role_code]])
            user.rules.set(rules)

    # ---------- 场景模板 ----------
    def _ensure_scenes(self) -> None:
        # 1) 报销审批流程：部门主管 → 金额 ≥1000 加签财务
        flow, _ = ApprovalFlow.objects.update_or_create(
            code="demo_expense",
            defaults={
                "name": "示例-费用报销审批",
                "is_active": True,
                "form_schema": [
                    {"key": "amount", "label": "报销金额（元）", "type": "number", "required": True},
                    {"key": "reason", "label": "报销事由", "type": "textarea", "required": True},
                ],
                "description": "开箱模板：金额 ≥1000 时追加财务审批节点",
            },
        )
        # 节点改写走版本化路径（生效行收口 + 新版本落行）：有在途演示单时旧行保留，
        # 在途单按自身钉住的版本推进；模板已应用则不空转版本号（幂等）。
        expense_nodes = [
            {
                "name": "部门主管审批",
                "order": 1,
                "approve_type": ApprovalFlowNode.ApproveType.OR,
                "assignee_type": ApprovalFlowNode.AssigneeType.LEADER,
            },
            {
                "name": "财务复核",
                "order": 2,
                "approve_type": ApprovalFlowNode.ApproveType.OR,
                "assignee_type": ApprovalFlowNode.AssigneeType.USER,
                "assignee_value": "demo_fin",
                "condition": {"field": "amount", "op": "gte", "value": 1000},
            },
        ]
        if not _template_applied(flow, expense_nodes):
            apply_definition(flow, expense_nodes, remark=TEMPLATE_VERSION_REMARK, snapshot_upsert=True)

        # 2) 入职登记表：绑定「入职审批流程」，演示表单与流程引擎联动
        onboarding_flow, _ = ApprovalFlow.objects.update_or_create(
            code="demo_onboarding",
            defaults={
                "name": "示例-入职登记审批",
                "is_active": True,
                "form_schema": [{"key": "days", "label": "试用天数", "type": "number"}],
                "description": "开箱模板：入职登记表绑定的审批流程",
            },
        )
        if not onboarding_flow.nodes.exists():
            ApprovalFlowNode.objects.create(
                flow=onboarding_flow,
                name="人事确认",
                order=1,
                approve_type=ApprovalFlowNode.ApproveType.OR,
                assignee_type=ApprovalFlowNode.AssigneeType.USER,
                assignee_value="demo_fin",
            )
        DynamicForm.objects.update_or_create(
            name="示例-入职登记表",
            defaults={
                "description": "开箱模板：含附件/日期范围/明细子表三种新控件，绑定入职审批流程",
                "is_active": True,
                "approval_flow": onboarding_flow,
                "schema": {
                    "fields": [
                        {"key": "name", "label": "姓名", "type": "input", "required": True},
                        {"key": "onboard_date", "label": "入职日期", "type": "date", "required": True},
                        {"key": "probation", "label": "试用期", "type": "daterange"},
                        {"key": "certificates", "label": "证件材料", "type": "upload"},
                        {
                            "key": "education",
                            "label": "教育经历",
                            "type": "table",
                            "columns": [
                                {"key": "school", "label": "学校", "type": "input"},
                                {"key": "year", "label": "毕业年份", "type": "number"},
                                {
                                    "key": "degree",
                                    "label": "学历",
                                    "type": "select",
                                    "options": ["本科", "硕士", "博士"],
                                },
                            ],
                        },
                    ]
                },
            },
        )

    def _summary(self) -> str:
        return (
            "\n开箱模板已就绪：\n"
            f"  账号：demo_staff（员工）/ demo_lead（研发主管）/ demo_fin（财务）  密码：{self.password}\n"
            "  组织：示例-研发部（主管 demo_lead）、示例-财务部\n"
            "  角色：示例-员工 / 示例-主管（菜单 + 权限点 + 字段权限 + 数据权限已配齐）\n"
            "  场景：费用报销审批流程、入职登记表（绑定入职登记审批流程）\n"
            "  下一步：以 demo_staff 登录 → 我的填报 → 填写入职登记表 → 提交 → 以 demo_lead/demo_fin 审批"
        )
