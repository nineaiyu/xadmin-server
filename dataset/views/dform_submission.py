#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""动态表单提交视图（自 dform 拆分，URL 路径 / 权限点 / 行为不变）。

填报与本人提交管理——普通用户按 creator 隔离（只见/只改本人提交），超管全量；
停用表单拒新提交（序列化器校验）；表单可挂审批流（提交门与重提见 dform_flow）。
导出：`export-data` 复用导出框架，列 = 固定列（提交号/表单/提交人/时间）+
按涉及表单 schema 展开的动态数据列；导出范围自动跟随列表筛选（含 creator 隔离）。
定义/提交类资源不做行级数据权限过滤（与 Dataset 同款处理）。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.plumbing import build_object_type
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter

from common.core.filter import BaseFilterSet
from common.core.modelset import BaseModelSet, OnlyExportDataAction
from common.core.permission_meta import shared_list_action
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import parse_bool
from common.utils.datasource import limit_datasource, truncation_detail
from dataset.models.dform import DynamicForm, DynamicFormSubmission
from dataset.serializers.dform import (
    DynamicFormSubmissionSerializer,
    MySubmissionListSerializer,
    SubmissionExportSerializer,
    export_dynamic_fields,
)
from dataset.utils.dform import trim_stale_schema_keys
from dataset.utils.dform_filter import MaterializedFilterMixin
from dataset.utils.dform_flow import create_flow_instance, resubmit_submission
from identity.utils.user_options import search_user_options

_EDIT_DENY = _("Only the creator can modify a submission")
_PENDING_DENY = _("The submission is in approval and cannot be modified")
_TERMINAL_DENY = _("The submission is finished (approved or cancelled) and cannot be modified")


class SubmissionFilter(MaterializedFilterMixin, BaseFilterSet):
    """提交筛选：表单/提交人 + 物化筛选列（`filter_data` JSON 条件，见 dform_filter）。"""

    class Meta:
        model = DynamicFormSubmission
        fields = ["form", "creator"]


class DynamicFormSubmissionViewSet(BaseModelSet, OnlyExportDataAction):
    """动态表单提交

    填报与本人提交管理；表单可挂审批流。

    导出：`export-data` 复用导出框架，列 = 固定列（提交号/表单/提交人/时间）+
    按涉及表单 schema 展开的动态数据列；导出范围自动跟随列表筛选（含 creator 隔离）。
    """

    queryset = DynamicFormSubmission.objects.select_related("form", "creator", "form__approval_flow").prefetch_related(
        "form__approval_flow__nodes"
    )
    serializer_class = DynamicFormSubmissionSerializer
    # 列表走轻量序列化器：列表页不渲染 form_schema / approval_trail，
    # 逐行展开 schema 与流程任务是「我的填报」列表的主开销；详情仍走读写序列化器
    list_serializer_class = MySubmissionListSerializer
    # 导出专用序列化器（get_serializer_class 按 {action}_serializer_class 自动识别）
    export_data_serializer_class = SubmissionExportSerializer
    ordering = ["-created_time"]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = SubmissionFilter

    def get_serializer_context(self) -> Any:
        context = super().get_serializer_context()
        if getattr(self, "action", None) == "export_data":
            context["dynamic_fields"] = export_dynamic_fields(self.filter_queryset(self.get_queryset()))
        return context

    @extend_schema(responses=get_default_response_schema())
    @shared_list_action(methods=["get"], detail=False, url_path="available-forms")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def available_forms(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """可填报表单

        启用中的表单；填报页数据源。

        表单定义属定义类资源，取值域不做行级数据权限过滤——否则普通员工必须先被
        授予「表单设计器」的接口权限才能填报（定义与填报共用同一个列表接口的历史
        耦合），配置门槛高且语义不合理。小集合接口：超过量级上限时截断并给出提示。
        """
        forms, truncated = limit_datasource(
            DynamicForm.objects.filter(is_active=True, is_template=False)
            .select_related("approval_flow")
            .prefetch_related("approval_flow__nodes"),
            name="available-forms",
        )
        data = [
            {
                "pk": form.pk,
                "name": form.name,
                "description": form.description,
                "schema": form.schema,
                "approval_required": form.approval_required,
                "approval_flow": form.approval_flow.name if form.approval_flow_id else None,
                "approval_flow_pk": str(form.approval_flow_id or "") or None,
                # 绑定流程的「发起人自选」节点：填报弹窗据此渲染选人控件
                "select_nodes": (
                    [
                        {"order": node.order, "name": node.name, "pool": node.assignee_value or ""}
                        for node in form.approval_flow.nodes.all()
                        if node.assignee_type == "select"
                    ]
                    if form.approval_flow_id
                    else []
                ),
            }
            for form in forms
        ]
        if truncated:
            return ApiResponse(data=data, detail=truncation_detail())
        return ApiResponse(data=data)

    @extend_schema(responses=get_default_response_schema())
    @shared_list_action(methods=["get"], detail=False, url_path="user-options")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def user_options(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """选人控件数据源

        关键字搜索或按主键回显（≤20 条，仅基本展示字段）

        填报链路的轻量数据源：关键字必填（不做通讯录全量枚举）；编辑既有提交时
        可带 pks 批量回显已选用户（同样字段收敛，仅主键命中）。
        权限与对应 list 权限同口径（见 packages/xadmin-common/common/core/permission.py 的 user-options
        特例），存量角色无需为控件单独授权。
        跨域功能选人：不套数据权限（显式豁免，理由与约束见 user_options 模块
        docstring——填报选人/过滤目标须可搜到全公司用户）。
        """
        data = search_user_options(
            keyword=request.query_params.get("keyword", ""),
            pks=request.query_params.get("pks", ""),
        )
        return ApiResponse(data=data)

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={"node_assignees": build_object_type()},
                description="重新提交：绑定流程含自选审批人节点时的选择（缺省沿用原单快照）",
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def resubmit(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """重新提交被驳回的填报

        仅申请人、仅驳回态；按当前数据重新发起流程实例
        """
        instance = self.get_object()
        ok, detail = resubmit_submission(instance, request.user, node_assignees=request.data.get("node_assignees"))
        if not ok:
            return ApiResponse(code=1001, detail=detail)
        return ApiResponse(detail=_("The submission has been resubmitted"))

    def _operation_approval_gate(self, request: Any) -> Any:
        """操作审批门：返回协议响应（412/403）表示请求中止；None = 放行继续执行业务。

        - 携令牌：消费一次性令牌（校验指纹/归属/有效期），成功放行；
        - 未携令牌：复用同一内容的在途审批单，否则新建并返回 412 待审批。
        """
        from approval.contracts import (
            APPROVAL_HEADER,
            APPROVAL_QUERY_PARAM,
            consume_approval,
            create_approval,
            find_active_pending,
            get_request_params,
            pending_response,
        )

        token = request.headers.get(APPROVAL_HEADER) or request.query_params.get(APPROVAL_QUERY_PARAM)
        if token:
            return consume_approval(request, token)
        approval = find_active_pending(request.user, request.method, request.path, get_request_params(request))
        if approval is None:
            approval = create_approval(self, request)
        return pending_response(approval)

    def _create_with_flow(self, serializer: Any) -> Any:
        """绑定审批流程的提交：事务内建行并发起流程实例，任一失败整体回滚。"""
        from django.db import transaction

        with transaction.atomic():
            submission = serializer.save(creator=self.request.user, modifier=self.request.user)
            ok, detail = create_flow_instance(
                submission,
                self.request.user,
                node_assignees=self.request.data.get("node_assignees"),
            )
            if not ok:
                raise ValidationError({"detail": detail})
        return ApiResponse(data=self.get_serializer(submission).data, detail=_("Application submitted"))

    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """提交

        数据校验先行 → 审批门 → 创建。

        审批分四支：
        - 草稿（as_draft=true）：暂存不提交，跳过审批（数据只做轻校验，提交时按 schema 严格校验）；
        - 绑定审批流程（form.approval_flow）：进入流程引擎，多级审批，终态回写提交状态；
        - approval_required：敏感操作审批（412 待审批 → 审批人通过 → 申请人携
          X-Approval-Id 重放，服务端校验 creator/指纹/一次性），消费成功才落库；
        - 其余：直接落库。
        """
        try:
            as_draft = parse_bool(request.data.get("as_draft", False))
        except ValueError:
            raise ValidationError({"as_draft": _("Invalid boolean value")}) from None
        serializer = self.get_serializer(
            data=request.data,
            context={**self.get_serializer_context(), "draft": as_draft},
        )
        serializer.is_valid(raise_exception=True)
        form = serializer.validated_data["form"]

        if as_draft:
            submission = serializer.save(
                creator=self.request.user,
                modifier=self.request.user,
                status=DynamicFormSubmission.Status.DRAFT,
            )
            return ApiResponse(data=self.get_serializer(submission).data, detail=_("Draft saved"))

        if form.approval_flow_id:
            return self._create_with_flow(serializer)

        if form.approval_required and not getattr(request.user, "is_superuser", False):
            gate = self._operation_approval_gate(request)
            if gate is not None:
                return gate

        self.perform_create(serializer)
        return ApiResponse(data=serializer.data)

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={
                    "data": build_object_type(),
                    "node_assignees": build_object_type(),
                },
                description=(
                    "草稿提交：按 schema 严格校验的数据（缺省沿用草稿已存数据）；"
                    "node_assignees 为绑定流程自选审批人节点的选择"
                ),
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def submit(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """提交草稿

        严格校验数据 → 流程引擎 / 操作审批 / 直接生效 三分支

        草稿本身允许缺必填（暂存语义），因此提交时在服务端统一补一次完整校验；
        校验通过后才写库或发起审批，失败返回 1001（草稿保持原样，用户可继续修改）。
        """
        from django.core.exceptions import ValidationError as DjangoValidationError

        from dataset.utils.dform import validate_submission_data
        from dataset.utils.dform_filter import build_filter_data

        instance = self.get_object()
        form = instance.form
        # 操作审批令牌只属于「无流程」分支：绑定流程时的提交由流程引擎把关（建实例
        # 失败即整体回滚），令牌在该分支不适用——先判分支、再谈消费，避免白耗令牌
        approval_gate = (
            form.approval_required and not getattr(request.user, "is_superuser", False) and not form.approval_flow_id
        )
        token = ""
        approved_replay = False
        if approval_gate:
            from approval.contracts import APPROVAL_HEADER, APPROVAL_QUERY_PARAM, consume_approval

            token = request.headers.get(APPROVAL_HEADER) or request.query_params.get(APPROVAL_QUERY_PARAM)
            # 操作审批重放（携令牌）先于终态守卫：审批通过（含「通过后自动落库」）后的重放
            # 在此返回成功语义。已生效单（status=""）按终态只读收敛后，普通写已被守卫拒绝，
            # 但携一次性令牌的重放不是改写（consume 校验 creator/指纹/一次性）——若先过守卫，
            # 重放会被终态 1003 拦下，「审批通过自动落库」的成功回执丢失。
            # 草稿/驳回态不在此消费：后续 schema 校验与流程发起都可能失败，令牌留到校验通过后
            if token and instance.status not in (
                DynamicFormSubmission.Status.DRAFT,
                DynamicFormSubmission.Status.REJECTED,
            ):
                response = consume_approval(request, token)
                if response is not None:
                    return response
                approved_replay = True

        guarded = self._creator_guard(instance, request)
        if guarded:
            return guarded

        if instance.status != DynamicFormSubmission.Status.DRAFT:
            return ApiResponse(code=1001, detail=_("Only draft submissions can be submitted"))

        data = request.data.get("data")
        if data is None:
            # 存储数据回填：schema 演进后草稿可能含已删字段的历史键，
            # 先裁剪再校验，否则草稿提交被 Unknown submission keys 卡死
            data = trim_stale_schema_keys(form.schema, instance.data or {})
        try:
            normalized = validate_submission_data(form.schema, data, user=request.user)
        except DjangoValidationError as exc:
            messages = getattr(exc, "messages", None) or [str(exc)]
            return ApiResponse(code=1001, detail=str(messages[0]))

        # 一次性令牌在校验通过后才消费（校验失败不白耗，申请人可修正数据后重试）
        if approval_gate and token and not approved_replay:
            response = consume_approval(request, token)
            if response is not None:
                return response
            approved_replay = True

        # 并发收敛（双击 / 重放）：事务 + 行锁内复核状态后再写库；配合
        # create_flow_instance 的源状态 CAS，两次并发提交只有一次能推进到 PENDING，
        # 另一次拿到可读提示而不是各自发起一个流程实例
        from django.db import transaction

        with transaction.atomic():
            locked = DynamicFormSubmission.objects.select_for_update().filter(pk=instance.pk).first()
            if locked is None:
                return ApiResponse(code=1001, detail=_("The submission does not exist"))
            if locked.status != DynamicFormSubmission.Status.DRAFT:
                return ApiResponse(code=1001, detail=_("Only draft submissions can be submitted"))
            instance = locked
            instance.data = normalized
            # 物化筛选列随数据同步（列表筛选走 JSON 包含查询）
            instance.filter_data = build_filter_data(form.schema, normalized)
            instance.save(update_fields=["data", "filter_data", "updated_time"])

            if form.approval_flow_id:
                ok, detail = create_flow_instance(
                    instance, request.user, node_assignees=request.data.get("node_assignees")
                )
                if not ok:
                    # 流程发起失败必须回滚：此时 data/filter_data 已写入（草稿回填时
                    # 还经过 trim_stale_schema_keys 裁剪），直接 return 会正常提交事务，
                    # 用户看到失败但历史键已被丢弃。
                    transaction.set_rollback(True)
                    return ApiResponse(code=1001, detail=detail)
                return ApiResponse(detail=_("Application submitted"))

            if approval_gate and not approved_replay:
                gate = self._operation_approval_gate(request)
                if gate is not None:
                    return gate

            # 操作审批令牌消费成功 / 无需审批：草稿转为已生效提交
            instance.status = ""
            instance.save(update_fields=["status", "updated_time"])
            return ApiResponse(detail=_("The submission has been saved"))

    def get_queryset(self) -> Any:
        queryset = super().get_queryset()
        user = self.request.user
        if getattr(user, "is_superuser", False):
            return queryset
        # creator 隔离：普通用户只见本人提交
        return queryset.filter(creator=user)

    def perform_create(self, serializer: Any) -> None:
        serializer.save(creator=self.request.user, modifier=self.request.user)

    def _creator_guard(self, instance: Any, request: Any, *, allow_superuser_terminal: bool = False) -> Any:
        if instance and not getattr(request.user, "is_superuser", False) and instance.creator_id != request.user.pk:
            return ApiResponse(code=1003, detail=_EDIT_DENY)
        # 审批中的提交不可改动：流程实例按提交快照推进，改动会造成两处数据不一致
        if instance and instance.status == DynamicFormSubmission.Status.PENDING:
            return ApiResponse(code=1003, detail=_PENDING_DENY)
        # 终态只读：已通过/已撤回的提交是审批留痕，申请人不得再改写或删除；
        # status=""（免审批直接生效）同样是留痕数据——可改写等于绕过审批留痕，
        # 故按「可编辑白名单」兜底（草稿/驳回态之外一律只读，新增状态默认只读）。
        # 管理面清理（改/删）对超管放行；提交动作不放行——终态单仍不是草稿。
        editable_states = (DynamicFormSubmission.Status.DRAFT, DynamicFormSubmission.Status.REJECTED)
        superuser_cleanup = allow_superuser_terminal and getattr(request.user, "is_superuser", False)
        if instance and instance.status not in editable_states and not superuser_cleanup:
            return ApiResponse(code=1003, detail=_TERMINAL_DENY)
        return None

    def update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        guarded = self._creator_guard(instance, request, allow_superuser_terminal=True)
        if guarded:
            return guarded
        # 草稿编辑走轻校验（允许缺必填）；非草稿（已生效/驳回等）保持 schema 完整校验
        draft = instance.status == DynamicFormSubmission.Status.DRAFT
        serializer = self.get_serializer(
            instance,
            data=request.data,
            partial=partial,
            context={**self.get_serializer_context(), "draft": draft},
        )
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return ApiResponse(data=serializer.data)

    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        instance = self.get_object()
        guarded = self._creator_guard(instance, request, allow_superuser_terminal=True)
        if guarded:
            return guarded
        return super().destroy(request, *args, **kwargs)

    def _needs_rowwise_delete(self) -> Any:
        """批量删除必须逐行：提交删除有归属/终态守卫（_creator_guard），
        批量 SQL 直删会绕过守卫硬删审批留痕（覆写契约见 docs/architecture/framework-cookbook.md）。"""
        return True

    def perform_destroy(self, instance: Any) -> Any:
        """删除守卫：批量删除逐行走与单删相同的 _creator_guard。

        守卫拒绝在此抛出，由批量分支归一为逐项 failures 明细（不静默跳过
        越权/终态项）；返回值必须回传（批量逐行分支以删除计数判定成功项）。
        """
        guarded = self._creator_guard(instance, self.request, allow_superuser_terminal=True)
        if guarded:
            detail = guarded.data.get("detail") if isinstance(guarded.data, dict) else None
            raise ValidationError(detail or _("Operation failed"))
        return super().perform_destroy(instance)
