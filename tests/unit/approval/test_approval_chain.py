# -*- coding: utf-8 -*-
"""敏感操作审批：多级审批链（审批规则 → 级次快照 → 逐级推进）。

覆盖：
- 规则匹配（优先级 / 停用跳过 / 未命中回退扁平单）；
- 建单快照（fail-closed：某级无可用人则不建单）+ 申请人剔除；
- 逐级推进（当前级投影切换 / 越级被拒 / 末级才落终态与令牌有效期）；
- 驳回终止（当前级 REJECTED、其余级 CANCELLED）、撤回/过期的级次清理；
- 待办口径（只有当前级候选人可见，与页签列表同源）。
"""

import datetime

import pytest
from django.db import connection
from django.db.models import Prefetch
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.permissions import AllowAny
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.viewsets import ViewSet

from approval.models.approval import ApprovalRequest
from approval.models.approval_rule import (
    ApprovalRequestStep,
    ApprovalRequestStepAction,
    ApprovalRule,
    ApprovalRuleLevel,
)
from approval.services.approval import (
    approve_request,
    can_act,
    cancel_request,
    expire_pending_approvals,
    pending_count_for,
    pending_queryset_for,
    reject_request,
    resolve_level_users,
    resolve_rule,
)
from approval.services.approval.chains import PENDING_STEPS_ATTR, pending_steps_prefetch
from approval.views.approval import ApprovalRequestViewSet
from common.core.approval import ApprovalRequired
from common.core.response import ApiResponse
from identity.models import DeptInfo, UserInfo, UserRole

pytestmark = pytest.mark.django_db

PENDING = ApprovalRequest.Status.PENDING
APPROVED = ApprovalRequest.Status.APPROVED
REJECTED = ApprovalRequest.Status.REJECTED


class DummyViewSet(ViewSet):
    """审批拦截测试对象（与 test_approval.py 同构：绕开菜单权限矩阵，只测链路）。"""

    permission_classes = [AllowAny]

    @ApprovalRequired()
    def destroy(self, request, pk=None):
        return ApiResponse(data={"executed": True, "pk": pk})


def _enable_interception(paths=None):
    from common.core.config import SysConfig

    SysConfig.set_value("APPROVAL_REQUIRED_PATHS", paths or [r"^/api/test/"])


def _dispatch_delete(user, path="/api/test/1"):
    factory = APIRequestFactory()
    request = factory.delete(path, {}, format="json")
    force_authenticate(request, user=user)
    return DummyViewSet.as_view({"delete": "destroy"})(request, pk="1")


@pytest.fixture
def chain_users(db):
    """三级审批人账号（不含申请人）。"""
    return [UserInfo.objects.create_user(username=f"lvl{index}", password="Test@123456") for index in (1, 2, 3)]


@pytest.fixture
def applicant(db, role):
    return UserInfo.objects.create_user(username="chain_applicant", password="Test@123456")


def _make_rule(usernames, path_patterns=None, methods=None, priority=0, is_active=True):
    rule = ApprovalRule.objects.create(
        name=f"规则-{priority}",
        path_patterns=path_patterns or [r"^/api/test/"],
        methods=methods or [],
        priority=priority,
        is_active=is_active,
    )
    for index, username in enumerate(usernames, start=1):
        ApprovalRuleLevel.objects.create(
            rule=rule,
            name=f"第{index}级",
            order=index,
            assignee_type=ApprovalRuleLevel.AssigneeType.USER,
            assignee_value=username,
        )
    return rule


def _create_chain(applicant, users, path_patterns=None):
    """建一张多级链审批单（走真实拦截链路）。"""
    _enable_interception()
    _make_rule([user.username for user in users], path_patterns=path_patterns)
    response = _dispatch_delete(applicant)
    assert response.status_code == 412, response.data
    return ApprovalRequest.objects.get(creator=applicant)


class TestResolveRule:
    def test_priority_wins(self, applicant, chain_users):
        _make_rule([chain_users[0].username], priority=0)
        high = _make_rule([chain_users[1].username], priority=10)
        assert resolve_rule("/api/test/1").pk == high.pk
        assert resolve_rule("/api/other/1") is None

    def test_inactive_skipped(self, chain_users):
        rule = _make_rule([chain_users[0].username], priority=5, is_active=False)
        assert resolve_rule("/api/test/1") is None
        rule.is_active = True
        rule.save(update_fields=["is_active"])
        assert resolve_rule("/api/test/1").pk == rule.pk


class TestResolveRuleMethod:
    """规则匹配的 HTTP 方法维度（空清单=全部方法；HEAD 按 GET 归一）。"""

    def test_method_filter_hits_and_misses(self, chain_users):
        rule = _make_rule([chain_users[0].username], methods=["DELETE"])
        assert resolve_rule("/api/test/1", "DELETE").pk == rule.pk
        assert resolve_rule("/api/test/1", "POST") is None
        # method 缺失（兼容调用）不做过滤
        assert resolve_rule("/api/test/1").pk == rule.pk

    def test_empty_methods_matches_all(self, chain_users):
        rule = _make_rule([chain_users[0].username])
        assert resolve_rule("/api/test/1", "POST").pk == rule.pk
        assert resolve_rule("/api/test/1", "DELETE").pk == rule.pk

    def test_head_normalized_to_get(self, chain_users):
        rule = _make_rule([chain_users[0].username], methods=["GET"])
        assert resolve_rule("/api/test/1", "HEAD").pk == rule.pk
        # GET 规则不匹配 POST（证明归一不是"全部放行"）
        assert resolve_rule("/api/test/1", "POST") is None

    def test_lowercase_method_normalized(self, chain_users):
        rule = _make_rule([chain_users[0].username], methods=["DELETE"])
        assert resolve_rule("/api/test/1", "delete").pk == rule.pk

    def test_priority_decided_after_method_filter(self, chain_users):
        low = _make_rule([chain_users[0].username], methods=["DELETE"], priority=1)
        high = _make_rule([chain_users[1].username], methods=["POST"], priority=10)
        assert resolve_rule("/api/test/1", "DELETE").pk == low.pk
        assert resolve_rule("/api/test/1", "POST").pk == high.pk
        assert resolve_rule("/api/test/1", "PUT") is None

    def test_create_approval_passes_request_method(self, applicant, chain_users, monkeypatch):
        """建单链路把请求方法传入匹配（锁定唯一调用点的传参口径）。"""
        import approval.services.approval.lifecycle as lifecycle

        seen = {}
        original = lifecycle.resolve_rule

        def spy(path, method=""):
            seen["path"], seen["method"] = path, method
            return original(path, method)

        monkeypatch.setattr(lifecycle, "resolve_rule", spy)
        _enable_interception()
        _make_rule([chain_users[0].username], methods=["DELETE"])
        response = _dispatch_delete(applicant)
        assert response.status_code == 412, response.data
        assert seen["method"] == "DELETE"
        assert ApprovalRequest.objects.filter(creator=applicant).exists()


class TestCreateChain:
    def test_builds_snapshot_and_first_level_projection(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        assert record.status == PENDING
        assert record.current_level == 1
        assert list(record.current_assignees.values_list("username", flat=True)) == ["lvl1"]
        steps = list(record.steps.order_by("order"))
        assert [step.order for step in steps] == [1, 2, 3]
        assert [step.status for step in steps] == [PENDING] * 3
        assert list(steps[0].assignees.values_list("username", flat=True)) == ["lvl1"]

    def test_applicant_excluded_from_level(self, applicant, chain_users):
        """级次里同时含申请人与他人：申请人被剔除，他人仍可审。"""
        _make_rule([f"{applicant.username},{chain_users[0].username}"])
        _enable_interception()
        response = _dispatch_delete(applicant)
        assert response.status_code == 412
        record = ApprovalRequest.objects.get(creator=applicant)
        assert list(record.current_assignees.values_list("username", flat=True)) == ["lvl1"]

    @pytest.mark.django_db(transaction=True)
    def test_level_without_available_user_rejects_build(self, applicant):
        """某级只有申请人自己（剔除后为空）→ fail-closed，不产生审批单。

        transaction=True：异常响应会标记请求事务回滚（ATOMIC_REQUESTS），默认的
        测试包裹事务下无法再查询（TransactionManagementError）。
        """
        _enable_interception()
        _make_rule([applicant.username])
        response = _dispatch_delete(applicant)
        assert response.data.get("code") != 1000
        assert ApprovalRequest.objects.filter(creator=applicant).exists() is False


class TestPostLevel:
    """按岗位级次：post=岗位 code 清单，仅启用且未删除岗位的在岗用户可审（不参与权限判定）。"""

    def test_post_level_resolves_holders(self, applicant, chain_users):
        from identity.models import Post

        post = Post.objects.create(name="安全员", code="chain_post_security")
        chain_users[0].posts.add(post)
        rule = ApprovalRule.objects.create(name="规则-岗位", path_patterns=[r"^/api/test/"], priority=0)
        ApprovalRuleLevel.objects.create(
            rule=rule,
            name="岗位级",
            order=1,
            assignee_type=ApprovalRuleLevel.AssigneeType.POST,
            assignee_value=post.code,
        )
        _enable_interception()
        response = _dispatch_delete(applicant)
        assert response.status_code == 412, response.data
        record = ApprovalRequest.objects.get(creator=applicant)
        assert list(record.current_assignees.values_list("username", flat=True)) == [chain_users[0].username]

    def test_soft_deleted_post_excluded(self, db):
        """软删除（回收站）岗位不参与级次解析；未知 code 同样为空（fail-closed 由 build_steps 兜底）。"""
        from approval.services.approval.chains import resolve_level_users
        from identity.models import Post

        post = Post.objects.create(name="财务专员", code="chain_post_finance")
        holder = UserInfo.objects.create_user(username="fin_holder", password="Test@123456")
        holder.posts.add(post)
        level = ApprovalRuleLevel(assignee_type=ApprovalRuleLevel.AssigneeType.POST, assignee_value=post.code)
        assert [user.pk for user in resolve_level_users(level)] == [holder.pk]
        post.deleted_at = timezone.now()
        post.save(update_fields=["deleted_at"])
        assert list(resolve_level_users(level)) == []

    @pytest.mark.django_db(transaction=True)
    def test_inactive_post_level_fails_closed(self, applicant):
        """岗位停用后该级无人可审 → 不建单（与「级次无可用用户」同口径）。"""
        from identity.models import Post

        post = Post.objects.create(name="实习生岗", code="chain_post_inactive", is_active=False)
        rule = ApprovalRule.objects.create(name="规则-停用岗位", path_patterns=[r"^/api/test/"], priority=0)
        ApprovalRuleLevel.objects.create(
            rule=rule,
            name="岗位级",
            order=1,
            assignee_type=ApprovalRuleLevel.AssigneeType.POST,
            assignee_value=post.code,
        )
        _enable_interception()
        response = _dispatch_delete(applicant)
        assert response.data.get("code") != 1000
        assert ApprovalRequest.objects.filter(creator=applicant).exists() is False


class TestAdvance:
    def test_level_by_level_until_final(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)

        ok, _detail = approve_request(record, chain_users[0], "初审通过")
        assert ok is True
        record.refresh_from_db()
        assert record.status == PENDING
        assert record.current_level == 2
        assert list(record.current_assignees.values_list("username", flat=True)) == ["lvl2"]
        first = record.steps.get(order=1)
        assert first.status == ApprovalRequestStep.Status.APPROVED
        assert first.approver_id == chain_users[0].pk
        assert first.comment == "初审通过"
        assert first.acted_at is not None

        ok, _detail = approve_request(record, chain_users[1])
        assert ok is True
        record.refresh_from_db()
        assert record.status == PENDING
        assert record.current_level == 3

        ok, _detail = approve_request(record, chain_users[2])
        assert ok is True
        record.refresh_from_db()
        assert record.status == APPROVED
        assert record.current_level == 0
        assert record.approver_id == chain_users[2].pk
        assert record.approved_at is not None
        assert record.expired_at is not None
        assert record.current_assignees.count() == 0
        assert record.steps.filter(status=PENDING).count() == 0

    def test_skip_level_rejected(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        ok, detail = approve_request(record, chain_users[1])
        assert ok is False
        # 断言与 gettext 同源（本机有 .mo 显中文、CI 无 .mo 显英文）
        assert str(_("You are not the approver of the current level")) in str(detail)
        record.refresh_from_db()
        assert record.current_level == 1
        assert record.status == PENDING

    def test_outsider_rejected(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        outsider = UserInfo.objects.create_user(username="outsider", password="Test@123456")
        ok, _detail = approve_request(record, outsider)
        assert ok is False
        assert record.steps.get(order=1).status == PENDING


class TestTerminalStates:
    def test_reject_terminates_chain(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        ok, _detail = reject_request(record, chain_users[0], "资料不合规")
        assert ok is True
        record.refresh_from_db()
        assert record.status == REJECTED
        assert record.reason == "资料不合规"
        assert record.current_level == 0
        assert record.current_assignees.count() == 0
        statuses = {step.order: step.status for step in record.steps.all()}
        assert statuses[1] == ApprovalRequestStep.Status.REJECTED
        assert statuses[2] == ApprovalRequestStep.Status.CANCELLED
        assert statuses[3] == ApprovalRequestStep.Status.CANCELLED

    def test_cancel_clears_pending_steps(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        ok, _detail = cancel_request(record, applicant)
        assert ok is True
        record.refresh_from_db()
        assert record.status == ApprovalRequest.Status.CANCELLED
        assert record.current_level == 0
        assert record.steps.filter(status=PENDING).count() == 0

    def test_expire_clears_pending_steps(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        ApprovalRequest.objects.filter(pk=record.pk).update(created_time=timezone.now() - datetime.timedelta(days=10))
        count = expire_pending_approvals(pending_days=3)
        assert count == 1
        record.refresh_from_db()
        assert record.status == ApprovalRequest.Status.EXPIRED
        assert record.current_level == 0
        assert record.steps.filter(status=PENDING).count() == 0
        assert record.current_assignees.count() == 0


class TestPendingScope:
    def test_scope_follows_current_level(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        assert pending_queryset_for(chain_users[0]).filter(pk=record.pk).exists()
        assert not pending_queryset_for(chain_users[1]).filter(pk=record.pk).exists()
        assert pending_count_for(chain_users[0]) == 1
        assert pending_count_for(chain_users[1]) == 0

        ok, _detail = approve_request(record, chain_users[0])
        assert ok is True
        assert not pending_queryset_for(chain_users[0]).filter(pk=record.pk).exists()
        assert pending_queryset_for(chain_users[1]).filter(pk=record.pk).exists()

    def test_mine_excluded_from_pending(self, applicant, chain_users):
        """申请人自己发起的单不进待办（在「我发起」页签处理）。"""
        record = _create_chain(applicant, chain_users)
        assert not pending_queryset_for(applicant).filter(pk=record.pk).exists()
        assert pending_count_for(applicant) == 0


class TestFlatFallback:
    def test_unmatched_path_keeps_flat_flow(self, normal_user, superuser):
        """规则存在但路径不匹配：保持扁平单（全局审批人），无级次。"""
        _enable_interception()
        _make_rule([normal_user.username], path_patterns=[r"^/api/other/"])
        response = _dispatch_delete(normal_user)
        assert response.status_code == 412
        record = ApprovalRequest.objects.get(creator=normal_user)
        assert record.current_level == 0
        assert record.steps.count() == 0
        ok, _detail = approve_request(record, superuser)
        assert ok is True
        record.refresh_from_db()
        assert record.status == APPROVED


def _submit_chain(applicant):
    """在已配置规则的前提下发起拦截（不新建规则）。"""
    _enable_interception()
    response = _dispatch_delete(applicant)
    assert response.status_code == 412, response.data
    return ApprovalRequest.objects.get(creator=applicant)


def _make_multi_rule(first_type, first_users, second_username):
    """两级规则：第一级为多人（OR/AND），第二级单人。"""
    rule = ApprovalRule.objects.create(name=f"多级-{first_type}", path_patterns=[r"^/api/test/"], priority=0)
    ApprovalRuleLevel.objects.create(
        rule=rule,
        name="多人级",
        order=1,
        approve_type=first_type,
        assignee_type=ApprovalRuleLevel.AssigneeType.USER,
        assignee_value=",".join(first_users),
    )
    ApprovalRuleLevel.objects.create(
        rule=rule,
        name="复核级",
        order=2,
        assignee_type=ApprovalRuleLevel.AssigneeType.USER,
        assignee_value=second_username,
    )
    return rule


class TestApproveType:
    """级内多人审批方式：或签（任一人通过）与会签（全部通过）。"""

    def test_or_advances_on_first_approve(self, applicant, chain_users):
        usernames = [chain_users[0].username, chain_users[1].username]
        _make_multi_rule("OR", usernames, chain_users[2].username)
        record = _submit_chain(applicant)
        assert record.steps.get(order=1).approve_type == "OR"

        ok, _detail = approve_request(record, chain_users[0])
        assert ok is True
        record.refresh_from_db()
        # 或签：一人通过即进入下一级
        assert record.current_level == 2
        assert record.steps.get(order=1).status == ApprovalRequestStep.Status.APPROVED

    def test_and_waits_until_all_approve(self, applicant, chain_users):
        usernames = [chain_users[0].username, chain_users[1].username]
        _make_multi_rule("AND", usernames, chain_users[2].username)
        record = _submit_chain(applicant)
        step = record.steps.get(order=1)
        assert step.approve_type == "AND"

        first_ok, detail = approve_request(record, chain_users[0], "我同意")
        assert first_ok is True
        # 会签未齐：返回「已记录，等待其他会签人 (1/2)」，当前级不推进
        assert "1/2" in str(detail)
        record.refresh_from_db()
        assert record.current_level == 1
        step.refresh_from_db()
        assert step.status == ApprovalRequestStep.Status.PENDING
        assert step.actions.filter(approver=chain_users[0]).count() == 1

        # 同一人重复提交：被唯一约束挡住
        again_ok, again_detail = approve_request(record, chain_users[0])
        assert again_ok is False
        assert str(_("You have already handled the current level")) in str(again_detail)

        # 第二人通过 → 该级完成并推进
        second_ok, _detail = approve_request(record, chain_users[1])
        assert second_ok is True
        record.refresh_from_db()
        assert record.current_level == 2
        step.refresh_from_db()
        assert step.status == ApprovalRequestStep.Status.APPROVED
        assert step.actions.count() == 2

    def test_and_reject_terminates_chain(self, applicant, chain_users):
        usernames = [chain_users[0].username, chain_users[1].username]
        _make_multi_rule("AND", usernames, chain_users[2].username)
        record = _submit_chain(applicant)

        ok, _detail = reject_request(record, chain_users[1], "不同意")
        assert ok is True
        record.refresh_from_db()
        assert record.status == REJECTED
        step = record.steps.get(order=1)
        assert step.status == ApprovalRequestStep.Status.REJECTED
        assert step.actions.filter(status=ApprovalRequestStepAction.Status.REJECTED).count() == 1

    def test_can_act_false_after_and_approved(self, applicant, chain_users):
        usernames = [chain_users[0].username, chain_users[1].username]
        _make_multi_rule("AND", usernames, chain_users[2].username)
        record = _submit_chain(applicant)
        approve_request(record, chain_users[0])
        record.refresh_from_db()
        # 会签已通过者不再可操作（前端按钮自然消失），未处理者仍可操作
        assert can_act(record, chain_users[0]) is False
        assert can_act(record, chain_users[1]) is True


class TestCanActPrefetch:
    """列表 can_act 的取数口径：预取后查询数与行数无关，判定结果与逐行查询一致。"""

    @staticmethod
    def _flags_and_queries(queryset, user):
        with CaptureQueriesContext(connection) as captured:
            rows = list(queryset)
            flags = [can_act(row, user) for row in rows]
        return flags, len(captured.captured_queries)

    def _make_records(self, applicant, users, count):
        _enable_interception()
        _make_multi_rule("AND", [user.username for user in users[:2]], users[2].username)
        # 路径逐条不同：同指纹在途单会被复用（防重复提交），无法造出多行
        for index in range(count):
            assert _dispatch_delete(applicant, path=f"/api/test/{index + 1}").status_code == 412
        return ApprovalRequest.objects.filter(creator=applicant)

    def test_list_queryset_carries_prefetch(self):
        """列表 queryset 必须携带级次/动作预取，否则 can_act 回落到逐行查询。"""
        view = ApprovalRequestViewSet()
        view.action = "list"
        lookups = view.optimize_queryset(ApprovalRequest.objects.all())._prefetch_related_lookups
        assert "current_assignees" in lookups
        assert any(isinstance(item, Prefetch) and item.prefetch_to == PENDING_STEPS_ATTR for item in lookups)

    def test_query_count_independent_of_rows(self, applicant, chain_users):
        records = self._make_records(applicant, chain_users, 4)
        prefetch = pending_steps_prefetch()
        approver = chain_users[0]

        flags_one, queries_one = self._flags_and_queries(
            records[:1].prefetch_related("current_assignees", prefetch), approver
        )
        flags_many, queries_many = self._flags_and_queries(
            records.prefetch_related("current_assignees", prefetch), approver
        )

        assert flags_one == [True]
        assert flags_many == [True] * 4
        # 行数翻 4 倍，查询数不变（主查询 + 候选人 / 级次 / 动作三条预取）
        assert queries_many == queries_one

    def test_prefetch_matches_per_row_queries(self, applicant, chain_users):
        """同一批数据：预取路径零查询、旧逐行路径每行 3 条，且结论一致。"""
        records = self._make_records(applicant, chain_users, 3)
        approver = chain_users[0]
        prefetched = list(records.prefetch_related("current_assignees", pending_steps_prefetch()))
        plain = list(records)

        with CaptureQueriesContext(connection) as captured:
            flags_prefetched = [can_act(row, approver) for row in prefetched]
        assert len(captured.captured_queries) == 0

        with CaptureQueriesContext(connection) as captured:
            flags_plain = [can_act(row, approver) for row in plain]
        assert len(captured.captured_queries) == 3 * len(plain)

        assert flags_prefetched == flags_plain == [True] * len(plain)


class TestChainCasLostRace:
    """链式终审 CAS 落败：通知/事件/自动落库一律不执行（终态唯一性优先）。

    历史缺陷：末级通过/驳回对主单的条件更新（CAS）返回值被丢弃——与申请人撤回
    并发时（撤回方只条件更新主单状态、不加锁），DB 已是 CANCELLED 仍发「已通过」
    通知、发 approved 事件并触发业务落库（已撤销的操作被系统代执行）。
    扁平路径（lifecycle.py）原有守卫，此处钉住链式路径同口径。
    """

    def _approve_to_last_level(self, applicant, chain_users):
        record = _create_chain(applicant, chain_users)
        ok, _detail = approve_request(record, chain_users[0], "初审通过")
        assert ok is True
        record.refresh_from_db()
        assert record.current_level == len(chain_users)
        return record

    def _capture_side_effects(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "approval.services.approval.lifecycle_chain.notify_applicant", lambda *a, **k: calls.append("notify")
        )
        monkeypatch.setattr(
            "approval.services.approval.lifecycle_chain._emit_approval_event", lambda *a, **k: calls.append("event")
        )
        monkeypatch.setattr(
            "approval.services.approval.lifecycle_chain.run_on_approved", lambda *a, **k: calls.append("run")
        )
        return calls

    def test_final_approve_cas_lost_no_side_effects(self, applicant, chain_users, monkeypatch):
        record = self._approve_to_last_level(applicant, chain_users[:2])

        # 模拟并发撤回抢先落主单终态（内存对象仍持 PENDING 快照的竞态窗口）
        ApprovalRequest.objects.filter(pk=record.pk).update(status=ApprovalRequest.Status.CANCELLED)
        calls = self._capture_side_effects(monkeypatch)

        ok, _detail = approve_request(record, chain_users[1])

        assert ok is False
        record.refresh_from_db()
        assert record.status == ApprovalRequest.Status.CANCELLED  # 撤回终态未被覆盖为 APPROVED
        assert record.consume_time is None
        assert calls == []  # 通知 / 事件 / 自动落库全部不执行

    def test_final_reject_cas_lost_no_side_effects(self, applicant, chain_users, monkeypatch):
        record = self._approve_to_last_level(applicant, chain_users[:2])

        # 模拟并发通过抢先落主单终态
        ApprovalRequest.objects.filter(pk=record.pk).update(status=ApprovalRequest.Status.APPROVED)
        calls = self._capture_side_effects(monkeypatch)

        ok, _detail = reject_request(record, chain_users[1], "迟到的驳回")

        assert ok is False
        record.refresh_from_db()
        assert record.status == ApprovalRequest.Status.APPROVED  # 通过终态未被覆盖为 REJECTED
        assert calls == []  # 通知 / 事件不执行


def test_role_level_includes_department_member(db):
    """审批规则 role 级次的成员解析包含部门挂角色。"""
    role = UserRole.objects.create(name="规则部门角色", code="rule_dept_role")
    dept = DeptInfo.objects.create(name="规则部门", code="rule_dept")
    dept.roles.add(role)
    member = UserInfo.objects.create_user(username="rule_dept_member", password="Test@123456", dept=dept)
    level = ApprovalRuleLevel(
        name="部门审批",
        order=1,
        assignee_type=ApprovalRuleLevel.AssigneeType.ROLE,
        assignee_value=role.code,
    )

    assert member in resolve_level_users(level)
