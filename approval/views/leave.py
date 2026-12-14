#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""请假申请：审批流引擎的第一个真实业务接入方。

- 新增即提交：创建成功立刻绑定「请假审批流程」发起实例（无可用流程时保留草稿并提示）；
- 撤回：仅申请人、仅审批中；通过/驳回在「流程审批」中心处理，业务单状态由引擎
  终态信号自动回写（本视图不含审批动作，避免出现第二套审批入口）；
- 取值域：超管全部；普通用户「我提交 ∪ 我审批过（待办/已办）」。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.plumbing import build_array_type, build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.filters import BaseFilterBackend, OrderingFilter

from approval.models.approval import ApprovalNodeTask
from approval.models.leave import Leave
from approval.serializers.leave import LeaveSerializer
from approval.utils.leave import cancel_leave, leave_conflict_queryset, leave_stats, submit_leave
from common.core.filter import BaseFilterSet
from common.core.modelset import BaseModelSet
from common.core.modelset.batch import normalize_pks
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema

# 业务码：保存成功但未能提交审批（已存草稿）。区别于成功 1000 与失败 1001，
# 前端据此给警告提示而不是成功/失败，避免用户把草稿当成已提交。
# 取 1008 而非早期沿用的 1002：1002 是审批令牌待审批（APPROVAL_PENDING_CODE）
# 语义，两义重载易误读（前端契约常量同步于 api/approval/leave.ts）。
LEAVE_DRAFT_SAVED_CODE = 1008


class LeaveFilter(BaseFilterSet):
    reason = filters.CharFilter(field_name="reason", lookup_expr="icontains")

    class Meta:
        model = Leave
        fields = ["leave_type", "status", "creator", "start_date", "end_date", "created_time", "reason"]


class LeaveScopeFilter(BaseFilterBackend):
    """页签取值域：scope=mine（我提交）/ todo（待我审批）/ done（我已办）。

    缺省 = 可见域（我提交 ∪ 我审批过）；审批中的单同时出现在申请人与审批人视图，
    属预期（与流程审批中心的页签口径一致）。
    """

    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> Any:
        user = request.user
        if not user or not user.is_authenticated:
            return queryset.none()
        scope = request.query_params.get("scope")
        if scope == "mine":
            return queryset.filter(creator=user)
        if scope == "todo":
            return queryset.filter(
                instance__tasks__status=ApprovalNodeTask.Status.PENDING, instance__tasks__assignee=user
            ).distinct()
        if scope == "done":
            return queryset.filter(instance__tasks__actor=user).distinct()
        return leave_conflict_queryset(queryset, user)


class LeaveViewSet(BaseModelSet):
    """请假申请"""

    queryset = Leave.objects.select_related("creator", "instance", "instance__current_node")
    serializer_class = LeaveSerializer
    filterset_class = LeaveFilter
    filter_backends = (DjangoFilterBackend, OrderingFilter, LeaveScopeFilter)
    ordering = ["-created_time"]
    ordering_fields = ["created_time", "start_date", "end_date", "days"]

    def get_queryset(self) -> Any:
        return leave_conflict_queryset(super().get_queryset(), self.request.user)

    def perform_create(self, serializer: Any) -> None:
        user = self.request.user
        serializer.save(creator=user, modifier=user, dept_belong=getattr(user, "dept", None))

    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """新增请假申请

        保存后立即提交审批；无可用审批人时保留草稿并以业务码 1008 返回
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        leave = serializer.instance
        ok, error = submit_leave(leave, request.user)
        leave.refresh_from_db()
        data = self.get_serializer(leave).data
        if not ok:
            return ApiResponse(code=LEAVE_DRAFT_SAVED_CODE, data=data, detail=_("Saved as draft: {}").format(error))
        return ApiResponse(data=data, detail=_("The leave request has been submitted for approval"))

    def perform_destroy(self, instance: Any) -> Any:
        if instance.status in (Leave.Status.PENDING, Leave.Status.APPROVED):
            raise ValidationError({"detail": _("Requests in approval or already approved cannot be deleted")})
        return super().perform_destroy(instance)

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={"pks": build_array_type(build_basic_type(OpenApiTypes.STR) or {})},
                required=["pks"],
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False, url_path="batch-destroy")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """批量删除

        审批中/已批准的申请不删除，但必须进入失败明细，避免管理员误以为全部删除。
        """
        pks = request.data if isinstance(request.data, (list, tuple)) else []
        # 主键类型安全归一：非法 UUID 直接进 filter 会在求值时抛 Django ValidationError
        # （DRF 处理器覆盖不到 → 500）；非法项交回基类归一流程记入失败明细
        valid_pks, _invalid = normalize_pks(Leave, pks)
        protected = {
            str(pk)
            for pk in self.get_queryset()
            .filter(pk__in=valid_pks, status__in=[Leave.Status.PENDING, Leave.Status.APPROVED])
            .values_list("pk", flat=True)
        }
        self.queryset = self.queryset.exclude(status__in=[Leave.Status.PENDING, Leave.Status.APPROVED])
        response = super().batch_destroy(request, *args, **kwargs)
        if protected:
            data = response.data.setdefault("data", {})
            failures = data.setdefault("failures", [])
            failures.extend(
                {"pk": pk, "detail": str(_("Leave request is pending or approved and cannot be deleted"))}
                for pk in sorted(protected)
            )
        return response

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def submit(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """提交审批（草稿或已驳回/已撤回的申请可重新提交）"""
        leave = self.get_object()
        ok, detail = submit_leave(leave, request.user)
        if not ok:
            return ApiResponse(code=1001, detail=detail)
        return ApiResponse(detail=_("The leave request has been submitted for approval"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def cancel(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """撤回申请（仅申请人、仅审批中）"""
        leave = self.get_object()
        ok, detail = cancel_leave(leave, request.user)
        if not ok:
            return ApiResponse(code=1001, detail=detail)
        return ApiResponse(detail=_("The leave request has been cancelled"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def stats(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """我的请假统计

        近 30 天：提交 / 审批中 / 已通过 / 已驳回
        """
        return ApiResponse(data=leave_stats(request.user))
