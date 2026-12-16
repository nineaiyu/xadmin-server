#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""敏感操作审批：多级审批链（规则匹配 / 级次快照 / 当前级助手）。

与流程引擎（ApprovalFlow）的分工：本模块只服务「拦截式审批」——保留 412 + 一次性
令牌协议，用显式的有序级次替代全局审批人集合；未命中规则的单保持单级扁平语义。
"""

import re
from typing import Any

from django.db.models import Prefetch
from django.utils.translation import gettext_lazy as _

#: 列表查询的待处理级次预取属性名（can_act 直接读内存，不再逐行查库）
PENDING_STEPS_ATTR = "pending_steps"
#: 级次内审批动作的预取属性名（会签「已处理」判定用）
STEP_ACTIONS_ATTR = "step_actions"


def normalize_rule_method(method: str) -> str:
    """请求方法归一：HEAD 探针按 GET 语义匹配（DRF 的 head 复用 get handler）。"""
    value = str(method or "").strip().upper()
    return "GET" if value == "HEAD" else value


def resolve_rule(path: str, method: str = "", exclude_pk: Any = None) -> Any:
    """按请求路径 + HTTP 方法匹配启用的审批规则：priority 大者优先，并列取创建时间新者。

    - method 为空 = 不约束方法（兼容既有调用，唯一真实调用点见 lifecycle.create_approval）；
    - 规则 methods 为空清单 = 全部方法（存量规则）；非空时请求方法（HEAD 归一为 GET）
      必须在清单内才继续参与路径匹配；
    - exclude_pk 用于「编辑规则时的影响面预览」：模拟排除当前规则后的命中结果。

    未命中返回 None（调用方回退全局审批人逻辑）；非法正则跳过不中断（与
    APPROVAL_REQUIRED_PATHS 的容错口径一致）。
    """
    from approval.models import ApprovalRule

    if not path:
        return None
    request_method = normalize_rule_method(method)
    queryset = ApprovalRule.objects.filter(is_active=True).prefetch_related("levels")
    if exclude_pk:
        queryset = queryset.exclude(pk=exclude_pk)
    for rule in queryset.order_by("-priority", "-created_time"):
        rule_methods = {str(item).strip().upper() for item in (rule.methods or []) if str(item).strip()}
        # method 缺失（兼容调用）不做过滤；规则未限定方法时全方法命中
        if rule_methods and request_method and request_method not in rule_methods:
            continue
        for pattern in rule.path_patterns or []:
            if not pattern:
                continue
            try:
                if re.search(str(pattern), path):
                    return rule
            except re.error:
                continue
    return None


def resolve_level_users(level: Any) -> Any:
    """级次候选人：user=用户名清单，role/post=角色/岗位 code 清单（仅启用账号，均支持逗号多值）。"""
    from identity.contracts import get_users_by_role_codes
    from identity.models import UserInfo

    values = [value.strip() for value in str(level.assignee_value or "").split(",") if value.strip()]
    if not values:
        return UserInfo.objects.none()
    if level.assignee_type == "role":
        return get_users_by_role_codes(values)
    if level.assignee_type == "post":
        # 岗位人员维度（不参与权限判定）：仅启用且未删除岗位的在岗用户
        return UserInfo.objects.filter(
            is_active=True,
            posts__is_active=True,
            posts__deleted_at__isnull=True,
            posts__code__in=values,
        ).distinct()
    return UserInfo.objects.filter(is_active=True, username__in=values)


def build_steps(rule: Any, applicant: Any) -> Any:
    """规则级次 → 建单快照数据；任一级无可用人（或仅申请人）＝ fail-closed。

    返回 ``(steps, error)``：steps 为 ``[{"order","name","assignee_type",
    "assignee_value","users"}]``；error 为可读文案（成功为 None）。
    """
    levels = list(rule.levels.order_by("order"))
    if not levels:
        return None, _("Approval rule {name} has no approval levels").format(name=rule.name)
    steps = []
    for level in levels:
        # 申请人不能自审：剔除后为空即该级无人可审（与全局审批人口径一致）
        users = [user for user in resolve_level_users(level) if user.pk != applicant.pk]
        if not users:
            return None, _("No available approver for level {order} of rule {name}").format(
                order=level.order, name=rule.name
            )
        steps.append(
            {
                "order": level.order,
                "name": level.name or "",
                "approve_type": level.approve_type,
                "assignee_type": level.assignee_type,
                "assignee_value": level.assignee_value or "",
                "users": users,
            }
        )
    return steps, None


def create_steps(approval: Any, steps: Any) -> Any:
    """按快照数据落级次行并绑定候选人（建单路径专用）。"""
    from approval.models import ApprovalRequestStep

    rows = []
    for item in steps:
        row = ApprovalRequestStep.objects.create(
            request=approval,
            name=item["name"],
            order=item["order"],
            approve_type=item.get("approve_type") or "OR",
            assignee_type=item["assignee_type"],
            assignee_value=item["assignee_value"],
        )
        row.assignees.set(item["users"])
        rows.append(row)
    return rows


def current_step(approval: Any) -> Any:
    """当前级 = 最早的 PENDING 级次（无链或已结束返回 None）。"""
    return approval.steps.filter(status="PENDING").order_by("order").first()


def pending_steps_prefetch() -> Any:
    """列表查询的级次预取：PENDING 级次（按 order）及其审批动作（含处理人）。

    列表逐行判定 can_act 需要「当前级 + 会签已处理动作」：不预取时每行各发三条
    查询（候选人 / 当前级 / 动作），行数越多越慢。本预取把这三处取数收敛为固定
    条数的查询，``can_act`` 直接读 ``PENDING_STEPS_ATTR`` / ``STEP_ACTIONS_ATTR``。
    """
    from approval.models.approval_rule import ApprovalRequestStep, ApprovalRequestStepAction

    return Prefetch(
        "steps",
        queryset=ApprovalRequestStep.objects.filter(status=ApprovalRequestStep.Status.PENDING)
        .order_by("order")
        .prefetch_related(
            Prefetch(
                "actions",
                queryset=ApprovalRequestStepAction.objects.select_related("approver"),
                to_attr=STEP_ACTIONS_ATTR,
            )
        ),
        to_attr=PENDING_STEPS_ATTR,
    )


def _pending_step(approval: Any) -> Any:
    """当前级读取：优先用预取结果（无预取时回退 current_step 查询）。"""
    steps = getattr(approval, PENDING_STEPS_ATTR, None)
    if steps is None:
        return current_step(approval)
    return steps[0] if steps else None


def _acted_in_step(step: Any, user: Any) -> bool:
    """该级是否已有此人的审批动作（优先用预取的 actions，避免逐行 exists 查询）。"""
    actions = getattr(step, STEP_ACTIONS_ATTR, None)
    if actions is None:
        return bool(step.actions.filter(approver=user).exists())
    return any(action.approver_id == user.pk for action in actions)


def can_act(approval: Any, user: Any) -> bool:
    """当前级候选人判定（扁平单恒 False：由全局审批人逻辑负责授权）。

    会签（AND）级已通过的人不再可操作（重复点击由动作层唯一约束兜底）：
    让「通过」按钮对已处理者自然消失，避免点了才报错。

    列表场景由视图 ``prefetch_related`` 提供 ``current_assignees`` 与本模块的
    ``pending_steps_prefetch()``：此处一律走关联管理器的内存结果（``.all()`` /
    预取属性），不再对预取对象追加 ``filter``——那会绕过缓存重新查库。
    """
    if not (user and getattr(user, "is_authenticated", False)):
        return False
    if (approval.current_level or 0) <= 0:
        return False
    if not any(item.pk == user.pk for item in approval.current_assignees.all()):
        return False
    step = _pending_step(approval)
    if step is not None and step.approve_type == "AND":
        return not _acted_in_step(step, user)
    return True


def sync_current_level(approval: Any, step: Any = None) -> None:
    """同步主单的当前级投影（列表展示与待办查询的唯一数据源）。

    权威数据在 steps 表；current_level/current_assignees 只是投影，必须在
    建单 / 逐级推进 / 终态（通过、驳回、撤回、过期）四处同步，否则会出现
    「列表显示有当前级、但没人能审」或反之的漂移。
    """
    from approval.models import ApprovalRequest

    if step is None:
        ApprovalRequest.objects.filter(pk=approval.pk).update(current_level=0)
        approval.current_assignees.clear()
        approval.current_level = 0
        return
    ApprovalRequest.objects.filter(pk=approval.pk).update(current_level=step.order)
    approval.current_assignees.set(step.assignees.all())
    approval.current_level = step.order
