#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""动态表单视图。

- DynamicFormViewSet（管理员）：表单定义 CRUD（schema 写入侧校验）；
- DynamicFormSubmissionViewSet：填报与本人提交管理——普通用户按 creator 隔离
  （只见/只改本人提交），超管全量；停用表单拒新提交（序列化器校验）。

定义/提交类资源不做行级数据权限过滤（与 Dataset 同款处理）。
"""

from typing import Any

from django.db import transaction
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.plumbing import build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiRequest, extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter

from common.core.filter import BaseFilterSet
from common.core.modelset import BaseModelSet, ImpactPreviewAction
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from dataset.models.dform import DynamicForm
from dataset.serializers.dform import (
    DynamicFormListSerializer,
    DynamicFormSerializer,
)


class DynamicFormFilter(BaseFilterSet):
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")

    class Meta:
        model = DynamicForm
        fields = ["is_active", "approval_required"]


def _creator_guard(request: Any, instance: Any) -> Any:
    """非创建者写守卫（与 Dataset/大屏同口径）：拒绝时返回 1003 响应，否则 None。"""
    if instance and not getattr(request.user, "is_superuser", False) and instance.creator_id != request.user.pk:
        return ApiResponse(code=1003, detail=_("Only the creator can modify a form"))
    return None


class DynamicFormViewSet(BaseModelSet, ImpactPreviewAction):
    """动态表单

    创建者隔离，与 Dataset/大屏同口径。归属由创建者写守卫承担：定义类资源不做行级数据权限过滤（与 Dataset 同款），
    可读面不收敛；编辑/删除仅创建者（或超管）——单改/单删 1003 拒绝，批量删除
    走逐行分支归一为 failures 明细（不静默跳过）。

    模板（is_template）与表单共用一张表：列表默认只出表单（kind=templates 时
    只出模板，供「从模板新建」复用）；详情类动作（编辑/删除/取详情）不做过滤，
    模板因此可被直接维护。
    """

    queryset = DynamicForm.objects.all()
    serializer_class = DynamicFormSerializer
    # 列表走轻量序列化器：列表页只渲染 schema 字段数，schema 全文（设计器编辑、
    # 模板复用）经 retrieve 单条取，与「我的填报」列表的拆分同口径
    list_serializer_class = DynamicFormListSerializer
    ordering = ["-created_time"]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = DynamicFormFilter

    def get_queryset(self) -> Any:
        queryset = super().get_queryset()
        if getattr(self, "action", None) == "list":
            if self.request.query_params.get("kind") == "templates":
                return queryset.filter(is_template=True)
            return queryset.filter(is_template=False)
        return queryset

    def perform_create(self, serializer: Any) -> None:
        serializer.save(creator=self.request.user, modifier=self.request.user)

    def update(self, request: Any, *args: Any, **kwargs: Any) -> Any:

        partial = kwargs.pop("partial", False)
        # 行锁 + 版本比对：两个管理员并发编辑时，后写者拿到的是更新后的 updated_time
        with transaction.atomic():
            # 先走标准取对象（不存在 → 404 语义归一为可读 400），再按主键加锁：
            # 直接 select_for_update().get(pk=...) 会抛 DoesNotExist/ValidationError，
            # 两者都不在 DRF 处理器分支内，PATCH 不存在的表单会拿到 500
            existing = self.get_object()
            instance = self.get_queryset().select_for_update().get(pk=existing.pk)
            serializer = self.get_serializer(instance, data=request.data, partial=partial)
            serializer.is_valid(raise_exception=True)
            guarded = _creator_guard(request, instance)
            if guarded:
                return guarded
            self.perform_update(serializer)
        return ApiResponse(data=serializer.data)

    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        instance = self.get_object()
        guarded = _creator_guard(request, instance)
        if guarded:
            return guarded
        # 有提交的表单禁止删除：外键 CASCADE 会物理清空全部填报（审批留痕），
        # 而删除入口只是一次确认弹层。需要清理时先导出归档，再联系维护方处理。
        count = instance.submissions.count()
        if count:
            return ApiResponse(
                code=1001,
                detail=_("The form has {} submissions and cannot be deleted; export or archive them first").format(
                    count
                ),
            )
        return super().destroy(request, *args, **kwargs)

    def _needs_rowwise_delete(self) -> Any:
        """删除表单有逐行副作用（绑定流程的 form_schema 再同步，见 perform_destroy），
        批量删除必须走逐行分支（覆写契约见 docs/architecture/framework-cookbook.md）。"""
        return True

    def perform_destroy(self, instance: Any) -> Any:
        """删除表单后对绑定流程做 form_schema 再同步（其他绑定表单仍存在时重投影）。

        非创建者删除守卫：单删由 destroy() 提前返回 1003；批量删除走逐行分支，
        此处抛出的拒绝被归一为 failures 明细（批量响应不静默跳过越权项）。
        返回值必须回传（批量逐行分支以删除计数判定成功项，丢弃会把已删项误报
        「未删除」——同 ScheduleDeleteGuardMixin 的口径）。
        """
        if not getattr(self.request.user, "is_superuser", False) and instance.creator_id != self.request.user.pk:
            raise ValidationError(_("Only the creator can modify a form"))
        count = instance.submissions.count()
        if count:
            raise ValidationError(
                _("The form has {} submissions and cannot be deleted; export or archive them first").format(count)
            )
        from dataset.utils.dform_flow import resync_flow_after_unbind

        flow_id = instance.approval_flow_id
        result = super().perform_destroy(instance)
        resync_flow_after_unbind(flow_id)
        return result

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=True, url_path="schema-history")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def schema_history(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """schema 版本历史

        新 → 旧：每项含 schema 全文，供查看/对比/回滚

        保留最近 MAX_SCHEMA_HISTORY（20）个版本；版本号单调递增，回滚同样生成新版本。
        """
        form = self.get_object()
        return ApiResponse(
            data={
                "current": form.schema_version or 1,
                "updated_time": form.updated_time.isoformat() if form.updated_time else "",
                "history": list(form.schema_history or []),
            }
        )

    @extend_schema(
        request=OpenApiRequest(
            build_object_type(
                properties={"version": build_basic_type(OpenApiTypes.INT)},
                required=["version"],
                description="要回滚到的历史版本号",
            )
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def rollback(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """回滚 schema 到指定历史版本

        应用其 schema 并生成新版本（历史保留，可再次回滚）

        写入校验与常规编辑同源（规范化 + 字段/联动校验），避免历史脏数据绕过校验落库。
        """
        form = self.get_object()
        # 回滚是写操作：与编辑/删除同口径的创建者守卫（此前只校验权限点，
        # 任何持 rollback 权限的角色都能改他人表单结构）
        guarded = _creator_guard(request, form)
        if guarded:
            return guarded
        try:
            version = int(request.data.get("version"))
        except (TypeError, ValueError) as exc:
            raise ValidationError(_("A schema version is required")) from exc
        with transaction.atomic():
            # 与常规编辑同口径加行锁：并发回滚/编辑不能基于同一旧快照互相覆盖
            locked = type(form).objects.select_for_update().get(pk=form.pk)
            target = next(
                (item for item in (locked.schema_history or []) if int(item.get("version") or 0) == version),
                None,
            )
            if target is None:
                raise ValidationError(_("Schema version {} does not exist").format(version))
            serializer = self.get_serializer(locked, data={"schema": target.get("schema") or {}}, partial=True)
            serializer.is_valid(raise_exception=True)
            self.perform_update(serializer)
            form = locked
        return ApiResponse(
            data=self.get_serializer(form).data,
            detail=_("Rolled back to schema version {}").format(version),
        )
