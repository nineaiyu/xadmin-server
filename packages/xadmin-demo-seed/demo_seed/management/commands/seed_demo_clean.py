#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一键卸载演示数据：清理 seed_demo_* 生成的全部数据，并回滚对内置种子的改写。

执行顺序（先业务数据、再批量用户、后组织，避免外键拦截）：

1. ``seed_demo_extras --clean-only``   岗位/标签打标/AI 会话/导出记录
   （须最先执行：打标清理依赖演示文件等对象仍存在）；
2. ``seed_demo_admin --clean-only``    对外演示账号 admin + 演示模式角色菜单回滚；
3. ``seed_demo_book --clean-only``     图书上架示例（菜单/权限点/流程/二次确认开关）；
4. ``seed_demo_content --clean-only``  通知/聊天/知识库/文件/委托/Webhook/应用；
5. ``seed_demo_leave --clean-only``    演示请假单与关联流程实例；
6. ``seed_demo_flows --clean-only``    演示流程实例/轻量审批单/表单提交；
7. ``seed_demo_users --clean-only``    批量演示用户（demo_数字 前缀，硬删；须先于组织清理：
   批量用户的 dept 落在 demo_rd/demo_fin，UserInfo.dept 为 PROTECT）；
8. ``seed_demo_org --clean-only``      示例组织/角色/四层权限/场景模板；
9. 回滚流程节点审批人改写（恢复 approval/seeds/approvalflownode.json 种子值）与
   演示版本快照（remark="演示审批人配置"，version 回落到现存快照）；
10. 回滚「演示部门」负责人（恢复 deptinfo 种子值）；
11. 清理残余演示用户（demo_flow_* 等，硬删；被业务数据引用拦截时降级软删并提示）。

内置定义类数据（``approval/seeds/`` 的流程定义、``dataset/seeds/sample/`` 的示例表单/数据集/看板等）
**不属于卸载范围**：它们由 ``load_init_json`` 维护，属于系统内置示例而非本批演示数据。
演示账号 admin 的清理严格限定用户名与非超管，绝不误伤 xadmin/isummer 等真实超管。

用法：

    python manage.py seed_demo_clean            # 卸载全部演示数据
"""

from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db.models import ProtectedError
from django.utils import timezone

from demo_seed.management.commands.seed_demo_org import TEMPLATE_VERSION_REMARK
from identity.models import DeptInfo, UserInfo
from system.contracts import read_model_rows

DEMO_USER_PREFIX = "demo_"
DEMO_ASSIGNEE_MARK = "demo_flow_"
DEMO_DEPT_CODE = "demo"
DEMO_VERSION_REMARK = "演示审批人配置"
#: 演示命令落下的版本快照备注（回滚时一并删除）
DEMO_VERSION_REMARKS = (DEMO_VERSION_REMARK, TEMPLATE_VERSION_REMARK)
# 内置种子模型（回滚依据：与 load_init_json 同一来源，保证口径一致；按层聚合）
NODE_SEED_MODEL = "approval.approvalflownode"
DEPT_SEED_MODEL = "identity.deptinfo"


def _load_seed(model_label: str) -> list[Any]:
    """读某模型各层全部种子行（含示例层）：回滚依据必须覆盖整条装载链。"""

    return read_model_rows(model_label, include_sample=True)


class Command(BaseCommand):
    help = "一键卸载全部演示数据（清理 seed_demo_* 生成的数据并回滚对内置种子的改写）"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--keep-users", action="store_true", help="保留演示用户（默认一并清理）")

    def handle(self, *args: Any, **options: Any) -> None:
        # 1) 各命令自清理（顺序 = 业务数据 → 批量用户 → 组织，避免外键拦截）
        call_command("seed_demo_extras", clean_only=True)
        call_command("seed_demo_admin", clean_only=True)
        call_command("seed_demo_book", clean_only=True)
        call_command("seed_demo_content", clean_only=True)
        call_command("seed_demo_leave", clean_only=True)
        call_command("seed_demo_flows", clean_only=True)
        # 批量用户须先于 seed_demo_org 清理：demo_rd/demo_fin 部门被 UserInfo.dept PROTECT
        call_command("seed_demo_users", clean_only=True)
        call_command("seed_demo_org", clean_only=True)

        # 2) 回滚对内置种子的改写
        self._restore_builtin_flow_nodes()
        self._restore_demo_dept_leader()

        # 3) 残余演示用户（demo_flow_* 等；org/users 未覆盖的部分）
        if not options["keep_users"]:
            self._remove_demo_users()

        self.stdout.write(self.style.SUCCESS("seed_demo_clean done"))

    # ---------------------------------------------------------------- 回滚

    def _restore_builtin_flow_nodes(self) -> None:
        """恢复演示命令改写的流程定义：种子行复活 + 演示落的新行退役 + 快照/版本回落。

        版本化改造后改版不再物理删除节点行：演示重绑与场景模板都走「收口旧行 +
        按新版本落新行」。卸载口径 = 把定义还原成种子文件的样子——种子行恢复
        「自 v1 起生效」，演示落下的新行退役（对任何版本都不再生效），演示版本
        快照删除、版本号回落到现存最新快照。审批人恢复严格限定：当前值含
        demo_flow_ 标记才改写为种子值。
        """
        from django.db import transaction

        from approval.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalFlowVersion

        demo_versions = ApprovalFlowVersion.objects.filter(remark__in=DEMO_VERSION_REMARKS)
        flow_ids = list(demo_versions.values_list("flow_id", flat=True).distinct())
        removed = demo_versions.delete()[0]
        self.stdout.write(f"removed demo flow version snapshots: {removed}")

        # 种子 pk 是字符串、ORM 主键是 UUID 对象：统一按字符串比对
        seed = {str(row["pk"]): row["fields"].get("assignee_value", "") for row in _load_seed(NODE_SEED_MODEL)}
        restored = 0
        with transaction.atomic():
            # 先退役演示落的新行，再复活种子行：同 order 不能在收口的瞬间并存
            # 两个生效行（条件唯一约束），顺序反了会撞约束
            retired = (
                ApprovalFlowNode.all_objects.filter(flow_id__in=flow_ids)
                .exclude(pk__in=list(seed))
                .update(version_to=1, updated_time=timezone.now())
            )
            for node in ApprovalFlowNode.all_objects.filter(pk__in=list(seed), flow_id__in=flow_ids):
                update_fields = []
                if node.version_to is not None or node.version_from != 1:
                    node.version_from, node.version_to = 1, None
                    update_fields += ["version_from", "version_to"]
                seed_value = seed.get(str(node.pk))
                if (
                    seed_value is not None
                    and DEMO_ASSIGNEE_MARK in (node.assignee_value or "")
                    and node.assignee_value != seed_value
                ):
                    node.assignee_value = seed_value
                    update_fields.append("assignee_value")
                if update_fields:
                    node.save(update_fields=[*update_fields, "updated_time"])
                    restored += 1
            for flow in ApprovalFlow.objects.filter(pk__in=flow_ids):
                latest = ApprovalFlowVersion.objects.filter(flow=flow).order_by("-version").first()
                target = latest.version if latest else 1
                if flow.version != target:
                    flow.version = target
                    flow.save(update_fields=["version", "updated_time"])
        self.stdout.write(f"restored builtin flow nodes: {restored}; retired demo rows: {retired}")

    def _restore_demo_dept_leader(self) -> None:
        """恢复「演示部门」负责人为种子值（seed_demo_leave 曾改写为演示审批人）。"""
        seed = {
            str(row["pk"]): row["fields"].get("leader")
            for row in _load_seed(DEPT_SEED_MODEL)
            if row["fields"].get("code") == DEMO_DEPT_CODE
        }
        restored = 0
        for pk, seed_leader in seed.items():
            dept = DeptInfo.objects.filter(pk=pk).first()
            if dept is not None and str(dept.leader_id) != str(seed_leader):
                dept.leader_id = seed_leader
                dept.save(update_fields=["leader", "updated_time"])
                restored += 1
        self.stdout.write(f"restored demo dept leader: {restored}")

    # ---------------------------------------------------------------- 用户

    def _remove_demo_users(self) -> None:
        # 硬删优先（彻底释放 username 唯一约束）；被业务数据引用拦截（PROTECT）时降级软删
        queryset = UserInfo.all_objects.filter(username__startswith=DEMO_USER_PREFIX)
        total = queryset.count()
        if not total:
            self.stdout.write("no remaining demo users")
            return
        try:
            deleted, _rows = queryset.delete()
            self.stdout.write(f"removed demo users (hard): {deleted}")
        except ProtectedError as error:
            soft_count = UserInfo.objects.filter(username__startswith=DEMO_USER_PREFIX).count()
            UserInfo.objects.filter(username__startswith=DEMO_USER_PREFIX).delete()
            self.stdout.write(
                self.style.WARNING(f"hard delete blocked ({error}); soft-deleted {soft_count} demo users instead")
            )
