#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""全量审批流引擎一期：

- ApprovalFlowViewSet：流程定义 CRUD（节点列表嵌套写入）；
- ApprovalInstanceViewSet：流程实例（我的申请/待办/已办）+ 发起 / 通过 / 驳回 /
  撤回 / 加签 / 转交（含批量）/ 批量 / 待办计数 / 统计 / 导出。

取值域：超管全部；普通用户「我发起 ∪ 待我审批 ∪ 我参与过 ∪ 我被抄送」
（visible_instances_for）。
"""

from typing import Any

from django.db.models import Prefetch, QuerySet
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

from approval.models.approval import ApprovalFlow, ApprovalInstance, ApprovalNodeTask
from approval.serializers.approval_flow import (
    ApprovalFlowSerializer,
    ApprovalInstanceExportSerializer,
    ApprovalInstanceSerializer,
)
from approval.services.approval_flow import (
    create_instance,
    visible_instances_for,
)
from approval.services.approval_flow.definition import rollback_flow
from approval.utils.approval_mfa import ensure_approval_action_confirmed
from approval.views.approval_instance_actions import ApprovalInstanceActionMixin
from approval.views.approval_rule import build_candidate_options
from common.core.filter import BaseFilterSet
from common.core.modelset import (
    BaseModelSet,
    BaseViewSet,
    DetailAction,
    ImpactPreviewAction,
    ListAction,
    RelationCountMixin,
    SearchColumnsAction,
    SearchFieldsAction,
)
from common.core.modelset.batch import normalize_pks
from common.core.modelset.import_export.export_actions import OnlyExportDataAction
from common.core.permission import user_has_permission
from common.core.permission_meta import shared_list_action
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from system.services.tag_filters import TagChoiceFilter, TagFilterBackend, TagFilterMixin, TaggedPrefetchMixin

#: 「全部在途」管理视角的权限点 path（无独立路由的功能授权，登记于 loadjson/menu.json）
ONGOING_PERMISSION_PATH = "api/approval/approval-instances/ongoing$"

#: 详情/动作响应的全量任务预取（流转时间线 + 节点进度消费）
TASK_PREFETCH_FIELDS: tuple[str, ...] = ("tasks", "tasks__assignee", "tasks__actor")

#: 列表/导出的当前待办预取（to_attr=pending_tasks，序列化器按属性优先读取）
PENDING_TASKS_PREFETCH = Prefetch(
    "tasks",
    queryset=ApprovalNodeTask.objects.filter(status=ApprovalNodeTask.Status.PENDING).select_related(
        "assignee", "actor"
    ),
    to_attr="pending_tasks",
)


class ApprovalFlowFilter(BaseFilterSet):
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")
    code = filters.CharFilter(field_name="code", lookup_expr="icontains")

    class Meta:
        model = ApprovalFlow
        fields = ["name", "code", "is_active", "created_time"]


class ApprovalFlowViewSet(RelationCountMixin, BaseModelSet, ImpactPreviewAction):
    """审批流程定义"""

    queryset = ApprovalFlow.objects.all()
    serializer_class = ApprovalFlowSerializer
    filterset_class = ApprovalFlowFilter
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    ordering = ["-created_time"]
    ordering_fields = ["created_time", "name", "updated_time"]
    select_related_fields = ("creator",)
    prefetch_related_fields = ("nodes",)

    def perform_destroy(self, instance: Any) -> Any:
        """有历史实例的流程禁止删除（实例对流程是 PROTECT，直删会 500，这里给可读错误）。"""
        if instance.instances.exists():
            raise ValidationError({"detail": _("A flow with applications cannot be deleted")})
        return super().perform_destroy(instance)

    @shared_list_action(methods=["get"], detail=False, url_path="candidate-options")  # type: ignore[untyped-decorator]
    def candidate_options(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """审批人候选目录

        流程设计器的审批人下拉与审批规则共用目录；与流程 list 权限同口径，
        避免只有流程编辑权限的角色拿到 403、下拉只能手填。
        """
        keyword = str(request.query_params.get("keyword") or "").strip()
        try:
            limit = int(request.query_params.get("limit") or 1000)
        except (TypeError, ValueError):
            limit = 1000
        return ApiResponse(data=build_candidate_options(keyword=keyword, limit=limit))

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

        有历史实例的流程不删除，但必须进入失败明细：静默跳过会让管理员误以为全部删除。
        """
        pks = request.data if isinstance(request.data, (list, tuple)) else []
        # 主键类型安全归一：非法 UUID 直接进 filter 会在求值时抛 Django ValidationError
        # （DRF 处理器覆盖不到 → 500）；非法项交回基类归一流程记入失败明细
        valid_pks, _invalid = normalize_pks(ApprovalFlow, pks)
        protected = {
            str(pk)
            for pk in self.get_queryset().filter(pk__in=valid_pks, instances__isnull=False).values_list("pk", flat=True)
        }
        self.queryset = self.queryset.filter(instances__isnull=True)
        response = super().batch_destroy(request, *args, **kwargs)
        if protected:
            data = response.data.setdefault("data", {})
            failures = data.setdefault("failures", [])
            failures.extend(
                {"pk": pk, "detail": str(_("Flow has instances and cannot be deleted"))} for pk in sorted(protected)
            )
        return response

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=True, url_path="versions")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def versions(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """流程定义版本列表（快照审计追溯）。"""
        flow = self.get_object()
        rows = flow.versions.order_by("-version").values("version", "remark", "created_time")
        return ApiResponse(data=list(rows))

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={
                    "version": build_basic_type(OpenApiTypes.INT),
                    "remark": build_basic_type(OpenApiTypes.STR),
                }
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=True, url_path="rollback")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def rollback(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """回滚到历史版本

        快照写入活定义并落新版本；在途实例按建单时钉住的版本继续，回滚只影响新单
        """
        ensure_approval_action_confirmed(request, "rollback")
        # 载荷以 body 为准；query 兜底兼容曾把 version 放 query 的旧客户端
        # （读写两侧契约测试已同步钉住 body 形态）
        version = request.data.get("version") or request.query_params.get("version")
        try:
            version = int(version)
        except (TypeError, ValueError):
            return ApiResponse(code=1004, detail=_("Operation failed. Abnormal data"))
        flow = self.get_object()
        ok, detail = rollback_flow(
            flow, version, remark=request.data.get("remark") or request.query_params.get("remark") or ""
        )
        if not ok:
            return ApiResponse(code=1004, detail=detail)
        return ApiResponse(detail=detail)


class ApprovalInstanceFilter(TagFilterMixin, BaseFilterSet):
    title = filters.CharFilter(field_name="title", lookup_expr="icontains")
    tag = TagChoiceFilter()
    flow_name = filters.CharFilter(field_name="flow_name", lookup_expr="icontains")

    class Meta:
        model = ApprovalInstance
        fields = ["title", "flow_name", "status", "flow", "creator", "created_time", "tag"]


class ApprovalInstanceScopeFilter(BaseFilterBackend):
    """页签取值域：scope=pending（待我审批）/ mine（我的申请）/ done（已办）/ cc（抄送我）/ ongoing（在途管理）。

    缺省 = 可见域（我发起 ∪ 待我审批 ∪ 我参与过 ∪ 我被抄送）；超管不设限。
    与 pending_count_for 同口径：本人发起的申请不计入待办（在「我的申请」处理）。

    scope=cc 只取「抄送人包含我」的实例：抄送语义是知会与只读参与，不能与待办混在
    默认列表里（默认可见域含抄送，但前端需要一个可单独查看的入口）。

    scope=ongoing 是**管理视角**（全部审批中的申请，供管理员巡看/催办），按权限点
    `ongoing:SystemApprovalInstance` 授权（超管天然具备）——普通用户只能看可见域。
    """

    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> Any:
        user = request.user
        if not user or not user.is_authenticated:
            return queryset.none()
        scope = request.query_params.get("scope")
        if scope == "ongoing":
            if not user_has_permission(user, ONGOING_PERMISSION_PATH, "GET"):
                raise PermissionDenied(_("You do not have permission to view all in-progress applications"))
            from approval.models.approval import ApprovalInstance as _Instance

            return queryset.filter(status=_Instance.Status.PENDING)
        if scope == "pending":
            return (
                queryset.filter(tasks__status=ApprovalNodeTask.Status.PENDING, tasks__assignee=user)
                .exclude(creator=user)
                .distinct()
            )
        if scope == "mine":
            return queryset.filter(creator=user)
        if scope == "done":
            return queryset.filter(tasks__actor=user).distinct()
        if scope == "cc":
            return queryset.filter(cc_users=user).distinct()
        return visible_instances_for(user)


class ApprovalInstanceViewSet(
    TaggedPrefetchMixin,
    BaseViewSet,
    # OnlyExportDataAction 继承 ListAction：必须排在 ListAction 之前，否则 MRO 冲突
    OnlyExportDataAction,
    ListAction,
    DetailAction,
    SearchFieldsAction,
    SearchColumnsAction,
    ApprovalInstanceActionMixin,
    GenericViewSet,
):
    """流程审批中心"""

    queryset = ApprovalInstance.objects.all()
    serializer_class = ApprovalInstanceSerializer
    filterset_class = ApprovalInstanceFilter
    filter_backends = (DjangoFilterBackend, OrderingFilter, ApprovalInstanceScopeFilter)
    ordering = ["-created_time"]
    ordering_fields = ["created_time", "finished_at"]
    select_related_fields = ("flow", "creator", "current_node")
    #: 全量任务预取（详情/动作响应：流转时间线 + 节点进度消费）
    prefetch_related_fields = TASK_PREFETCH_FIELDS
    #: 只渲染表格列的 action：任务预取收敛为「仅当前待办」（历史任务不进内存）
    pending_prefetch_actions = ("list", "export_data")
    # 通用标签：?tag=<标签名> 过滤 + 列表预取（TaggedPrefetchMixin）
    extra_filter_class = [TagFilterBackend]

    def optimize_queryset(self, queryset: Any) -> Any:
        """任务预取按 action 收敛：列表/导出只预取当前待办。

        历史实现在列表页把每条实例的全部节点任务 prefetch 进内存（随流程长度
        线性膨胀，而表格列只用 current_assignees / my_task）；列表与导出改取
        ``pending_tasks``（PENDING 任务，含处理人），详情与动作响应保持全量。
        """
        if getattr(self, "action", None) in self.pending_prefetch_actions and isinstance(queryset, QuerySet):
            original = self.prefetch_related_fields
            self.prefetch_related_fields = ()  # 实例级遮蔽：本次不预取全量任务
            try:
                queryset = super().optimize_queryset(queryset)
            finally:
                self.prefetch_related_fields = original
            return queryset.prefetch_related(PENDING_TASKS_PREFETCH)
        return super().optimize_queryset(queryset)

    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """发起申请

        按流程 form_schema 填写，落实例并进入首节点
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        flow = serializer.validated_data["flow"]
        instance, error = create_instance(
            flow=flow,
            applicant=request.user,
            title=serializer.validated_data.get("title"),
            form_data=serializer.validated_data.get("form_data") or {},
            # 抄送人：发起时追加（与节点级默认抄送合并，去重）
            cc_users=request.data.get("cc_users") or [],
            # 驳回重提：原实例关联（引擎侧校验同申请人 + 同流程后才建立）
            source_instance=request.data.get("source_instance"),
            # 发起人自选审批人（select 节点必填，引擎侧做候选池与有效性校验）
            node_assignees=serializer.validated_data.get("node_assignees"),
        )
        if error:
            raise ValidationError({"detail": error})
        assert instance is not None  # 引擎契约：error 为空时必有实例（此处仅作类型收窄）
        instance.refresh_from_db()
        return ApiResponse(data=self.get_serializer(instance).data, detail=_("Application submitted"))

    def get_serializer_class(self) -> Any:
        """导出走轻量序列化器（仅表格列，不含 tasks/表单快照）。

        注意不能覆写 ``export_data``——DRF 的路由收集依赖 ``@action`` 装饰器写在方法上，
        覆写会丢掉标记导致 404；这里按 action 名切换序列化器。
        """
        if getattr(self, "action", None) == "export_data":
            return ApprovalInstanceExportSerializer
        return ApprovalInstanceSerializer
