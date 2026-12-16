#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审批中心：审批单查询 / 通过 / 驳回 / 撤回 / 批量通过 / 批量驳回 / 待办计数 / 统计。

取值域不走通用数据权限：超管可见全部，普通用户可见「我发起的 + 待我审批
（PENDING，不含本人发起）+ 我审批过的」，与待办口径一致。
"""

from typing import Any

from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.plumbing import build_array_type, build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import BaseFilterBackend, OrderingFilter
from rest_framework.viewsets import GenericViewSet

from approval.models.approval import ApprovalRequest
from approval.serializers.approval import ApprovalRequestDetailSerializer, ApprovalRequestSerializer
from approval.services.approval import (
    approval_stats,
    approve_request,
    can_approve,
    cancel_request,
    pending_count_for,
    pending_queryset_for,
    pending_steps_prefetch,
    reject_request,
)
from approval.utils.approval_mfa import ensure_approval_action_confirmed
from approval.views.approval_instance_batch import (
    MAX_BATCH_INSTANCES,
    missing_pk_failures,
    normalize_uuid_pks,
)
from common.core.filter import BaseFilterSet
from common.core.modelset import BaseViewSet, DetailAction, ListAction, SearchColumnsAction, SearchFieldsAction
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger

logger = get_logger(__name__)


class ApprovalRequestFilter(BaseFilterSet):
    module = filters.CharFilter(field_name="module", lookup_expr="icontains")
    path = filters.CharFilter(field_name="path", lookup_expr="icontains")

    class Meta:
        model = ApprovalRequest
        fields = ["module", "path", "method", "status", "creator", "created_time"]


class ApprovalScopeFilter(BaseFilterBackend):
    """审批单取值域 + 页签 scope 过滤。

    - scope=pending（待我审批）：PENDING 且我可审批（超管或属审批人集合）
    - scope=mine（我发起的）：creator=self
    - 缺省：我发起的 ∪ 待我审批 ∪ 我审批过的；超管不设限

    注意：本类不继承 DjangoFilterBackend（后者会再次执行 filterset，属重复过滤），
    字段过滤由 filter_backends 里独立的 DjangoFilterBackend 负责。
    """

    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> Any:
        user = request.user
        if not user or not user.is_authenticated:
            return queryset.none()
        scope = request.query_params.get("scope")
        if scope == "pending":
            # 待办口径与 pending_count_for 共用同一函数（角标数与页签行数必须一致）：
            # 扁平单给全局审批人，多级链单只给当前级候选人，本人发起恒排除。
            # 以 pk 子查询与传入 queryset 求交：保留 DjangoFilterBackend 的筛选、
            # OrderingFilter 的排序与 get_queryset 的取值域，不能直接返回新 queryset。
            return queryset.filter(pk__in=pending_queryset_for(user).values("pk"))
        if scope == "mine":
            return queryset.filter(creator=user)
        if user.is_superuser:
            return queryset
        # 缺省页签：我发起的 ∪ 我审批过的 ∪ 我当前可审的（含多级链当前级候选人）
        mine = Q(creator=user) | Q(approver=user) | Q(current_level__gt=0, current_assignees=user)
        if can_approve(user):
            mine |= Q(status=ApprovalRequest.Status.PENDING, current_level=0)
        return queryset.filter(mine).distinct()


class ApprovalRequestViewSet(
    BaseViewSet,
    ListAction,
    DetailAction,
    SearchFieldsAction,
    SearchColumnsAction,
    GenericViewSet,
):
    """审批中心"""

    queryset = ApprovalRequest.objects.all()
    serializer_class = ApprovalRequestSerializer
    filterset_class = ApprovalRequestFilter
    filter_backends = (DjangoFilterBackend, OrderingFilter, ApprovalScopeFilter)
    ordering = ["-created_time"]
    ordering_fields = ["created_time"]
    select_related_fields = ("creator", "approver")
    # current_assignees（当前级候选人投影）列表逐行展示：prefetch 避免 N+1；
    # pending_steps 为 can_act 的级次/动作预取（同样逐行消费，见 chains.pending_steps_prefetch）
    prefetch_related_fields = ("current_assignees", pending_steps_prefetch())

    def get_serializer_class(self) -> Any:
        # 详情额外返回 steps（多级审批链进度），列表保持轻量
        if self.action == "retrieve":
            return ApprovalRequestDetailSerializer
        return ApprovalRequestSerializer

    def _get_actionable(self, request: Any) -> Any:
        """取审批单并校验审批权限：多级链 = 当前级候选人；扁平单 = 超管或审批人集合。

        申请人不能自审在引擎动作内判断（保持与批量入口同一收口点）。
        """
        approval = self.get_object()
        if (approval.current_level or 0) > 0:
            # 只做「当前级候选人」粗判；「本会签级已处理」由引擎返回可读业务提示，
            # 避免重复点击得到 403 被误判为权限问题
            if not approval.current_assignees.filter(pk=request.user.pk).exists():
                raise PermissionDenied(_("Permission denied"))
            return approval
        if not (request.user.is_superuser or can_approve(request.user)):
            raise PermissionDenied(_("Permission denied"))
        return approval

    def _missing_pk_failures(self, pks: Any, handled_pks: Any) -> list[Any]:
        """取值域外/已失效 pk 的失败明细（共享实现见 approval_instance_batch）。"""
        return missing_pk_failures(pks, handled_pks)

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={
                    "pks": build_array_type(build_basic_type(OpenApiTypes.STR) or {}),
                },
                required=["pks"],
                description="主键列表",
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False, url_path="batch-approve")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_approve(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """批量通过审批单"""
        ensure_approval_action_confirmed(request, "batch_approve")
        # 授权收口：全局审批人（超管 / 角色或权限反查）直接放行；多级链候选人
        # 至少要是某张在途单的当前级候选（更细的逐单校验在引擎内完成，
        # 无权处理的单进入 failed 明细，而不是整体 403）
        if not (request.user.is_superuser or can_approve(request.user)):
            if not pending_queryset_for(request.user).exists():
                raise PermissionDenied(_("Permission denied"))
        pks = request.data.get("pks") or []
        if not isinstance(pks, (list, tuple)) or not pks:
            raise ValidationError(_("Please select the data to operate"))
        if len(pks) > MAX_BATCH_INSTANCES:
            raise ValidationError(_("Too many applications in one batch (max {})").format(MAX_BATCH_INSTANCES))
        valid_pks, failures = normalize_uuid_pks(pks)
        succeeded, handled_pks = 0, set()
        for approval in self.filter_queryset(self.get_queryset()).filter(pk__in=valid_pks):
            handled_pks.add(str(approval.pk))
            ok, detail = approve_request(approval, request.user)
            if ok:
                succeeded += 1
            else:
                failures.append({"pk": str(approval.pk), "detail": str(detail)})
        failures.extend(self._missing_pk_failures(valid_pks, handled_pks))
        return ApiResponse(
            data={
                "succeeded": succeeded,
                "failures": failures,
            },
            detail=_("Operation successful. Approved {} data").format(succeeded),
        )

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={
                    "pks": build_array_type(build_basic_type(OpenApiTypes.STR) or {}),
                    "reason": build_basic_type(OpenApiTypes.STR),
                },
                required=["pks", "reason"],
                description="主键列表 + 驳回原因",
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False, url_path="batch-reject")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_reject(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """批量驳回审批单

        原因必填；逐单校验状态与审批人，返回成功数与被拒明细
        """
        ensure_approval_action_confirmed(request, "batch_reject")
        # 授权收口同 batch_approve：全局审批人或某张在途单的当前级候选人
        if not (request.user.is_superuser or can_approve(request.user)):
            if not pending_queryset_for(request.user).exists():
                raise PermissionDenied(_("Permission denied"))
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise ValidationError(_("Rejection reason is required"))
        pks = request.data.get("pks") or []
        if not isinstance(pks, (list, tuple)) or not pks:
            raise ValidationError(_("Please select the data to operate"))
        if len(pks) > MAX_BATCH_INSTANCES:
            raise ValidationError(_("Too many applications in one batch (max {})").format(MAX_BATCH_INSTANCES))
        valid_pks, failures = normalize_uuid_pks(pks)
        succeeded, handled_pks = 0, set()
        for approval in self.filter_queryset(self.get_queryset()).filter(pk__in=valid_pks):
            handled_pks.add(str(approval.pk))
            ok, detail = reject_request(approval, request.user, reason)
            if ok:
                succeeded += 1
            else:
                failures.append({"pk": str(approval.pk), "detail": str(detail)})
        failures.extend(self._missing_pk_failures(valid_pks, handled_pks))
        return ApiResponse(
            data={
                "succeeded": succeeded,
                "failures": failures,
            },
            detail=_("Operation successful. Rejected {} data").format(succeeded),
        )

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="pending-count")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def pending_count(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """待我审批数

        轻量接口：供顶栏/页签角标轮询，服务端 10s 短缓存，非审批人返回 0
        """
        return ApiResponse(data={"pending": pending_count_for(request.user)})

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def stats(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """审批统计

        近 30 天：我提交 / 我通过 / 我驳回 / 平均审批时长 / 我的待办
        """
        return ApiResponse(data=approval_stats(request.user))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def approve(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """通过审批单

        可选 comment：多级链逐级留痕
        """
        ensure_approval_action_confirmed(request, "approve")
        approval = self._get_actionable(request)
        comment = (request.data.get("comment") or "").strip()
        ok, detail = approve_request(approval, request.user, comment)
        if not ok:
            return ApiResponse(code=1001, detail=detail)
        # 会签未齐时引擎返回「已记录，等待其他会签人 (n/m)」的 detail，原样透传
        return ApiResponse(detail=detail or _("The approval request has been approved"))

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={"reason": build_basic_type(OpenApiTypes.STR)},
                required=["reason"],
                description="驳回原因",
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def reject(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """驳回审批单（必填原因）"""
        ensure_approval_action_confirmed(request, "reject")
        approval = self._get_actionable(request)
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise ValidationError(_("Rejection reason is required"))
        ok, detail = reject_request(approval, request.user, reason)
        if not ok:
            return ApiResponse(code=1001, detail=detail)
        return ApiResponse(detail=_("The approval request has been rejected"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def cancel(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """撤回审批单（仅申请人、仅待审批）"""
        ensure_approval_action_confirmed(request, "cancel")
        approval = self.get_object()
        ok, detail = cancel_request(approval, request.user)
        if not ok:
            return ApiResponse(code=1001, detail=detail)
        return ApiResponse(detail=_("The approval request has been cancelled"))
