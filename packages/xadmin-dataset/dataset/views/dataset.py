#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据集与仪表盘视图。

数据集：CRUD + `columns`（设计器元数据）/ `execute`（行数据，数据权限过滤）/
`aggregate`（聚合序列，图表数据源）。执行动作必须经权限菜单节点访问
（非超管的 user.menu 上下文由 IsAuthenticated 写入）。

仪表盘：CRUD，可见性两档——personal 仅创建者，shared 全员只读；
更新/删除仅创建者与超管（对象级校验）。
"""

from typing import Any

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter

from common.core.filter import BaseFilterSet
from common.core.modelset import BaseModelSet, ImpactPreviewAction, RelationCountMixin
from common.core.permission import get_user_permission_codes
from common.core.permission_meta import shared_list_action
from common.core.response import ApiResponse
from common.core.throttle import DatasetQueryThrottleMixin
from common.swagger.utils import get_default_response_schema
from common.utils import parse_bool
from dataset.models.dataset import Dashboard, Dataset
from dataset.models.visibility import visible_queryset
from dataset.serializers.dataset import (
    DashboardSerializer,
    DatasetListSerializer,
    DatasetSerializer,
)
from dataset.utils.dataset import aggregate_dataset, designer_meta_payload, execute_dataset, validate_filters


class DatasetFilter(BaseFilterSet):
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")

    class Meta:
        model = Dataset
        fields = ["bound_model", "visibility"]


class DatasetViewSet(RelationCountMixin, BaseModelSet, ImpactPreviewAction, DatasetQueryThrottleMixin):
    """数据集"""

    queryset = Dataset.objects.all()
    serializer_class = DatasetSerializer
    # 列表走轻量序列化器：filters / ordering 是编辑弹窗专用的定义细节，
    # 列表页与执行预览都不读（弹窗按 retrieve 取详情回填，见 DatasetListSerializer）
    list_serializer_class = DatasetListSerializer
    ordering = ["-created_time"]
    filterset_class = DatasetFilter
    # 定义类资源不做行级数据权限过滤（可见性语义 = 创建者/共享，见 get_queryset）；
    # 数据权限作用于数据集执行的**业务数据**，而非数据集定义本身
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    # 执行/聚合是重 DB 操作（大表聚合、明细物化）：按用户维度限流防聚合风暴
    dataset_query_actions = ("execute", "aggregate")

    def get_queryset(self) -> Any:
        # 两档可见性：personal 仅创建者；shared 全员（含创建者）可读
        # 判定单源在 dataset.models.visibility（大屏引用校验等链路复用同一口径）
        return visible_queryset(super().get_queryset(), self.request.user)

    def _perform_write_guard(self, serializer: Any) -> Any:
        """非创建者不得修改/删除他人数据集（共享只读）。"""
        instance = getattr(serializer, "instance", None)
        user = self.request.user
        if instance and not getattr(user, "is_superuser", False) and instance.creator_id != user.pk:
            return ApiResponse(code=1003, detail=_("Only the creator can modify a dataset"))
        return None

    def perform_create(self, serializer: Any) -> None:
        serializer.save(creator=self.request.user, modifier=self.request.user)

    def update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        guarded = self._perform_write_guard(serializer)
        if guarded:
            return guarded
        self.perform_update(serializer)
        return ApiResponse(data=serializer.data)

    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        instance = self.get_object()
        if not getattr(request.user, "is_superuser", False) and instance.creator_id != request.user.pk:
            return ApiResponse(code=1003, detail=_("Only the creator can modify a dataset"))
        return super().destroy(request, *args, **kwargs)

    def get_batch_destroy_queryset(self, queryset: Any) -> Any:
        # 与单条 destroy 同口径：非创建者不得批量删除他人（含共享）数据集
        if getattr(self.request.user, "is_superuser", False):
            return queryset
        return queryset.filter(creator=self.request.user)

    @extend_schema(responses=get_default_response_schema())
    @shared_list_action(methods=["get"], detail=False, url_path="meta")  # type: ignore[untyped-decorator]
    def meta(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """设计器元数据

        模型白名单、字段清单与可用的 JSON 路径根字段（短 TTL 缓存）

        与数据集 list 同权限口径：只读定义元数据不额外要求独立权限点。
        """
        # 设计器字段清单属 schema 面：只对具备数据集编辑权限的角色下发，
        # 避免仅有列表权限的用户枚举全部数据模型/字段
        if not getattr(request.user, "is_superuser", False):
            codes = get_user_permission_codes(request.user, "POST")
            codes |= get_user_permission_codes(request.user, "PATCH")
            if not {"create:DataDataset", "partialUpdate:DataDataset"} & codes:
                return ApiResponse(code=1003, detail=_("No permission to read dataset designer metadata"))
        return ApiResponse(data=designer_meta_payload())

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="execute")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def execute(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """执行数据集

        行级数据权限随调用者过滤，fail-closed

        ``count_only=true``：仅取行数（数字卡场景，跳过行物化）。
        ``max_rows``：预览侧行数上限（与数据集 row_limit 取小者下推 SQL），
        报表预览按展示口径收数，不在前端物化后切片（按展示口径收数）。
        ``filters``：请求级行过滤（卡片下钻），与数据集定义 filters 叠加，
        校验口径同保存侧（``validate_filters``：字段白名单 + op 白名单 + 类型），
        并按浏览者字段权限收敛（无该列权限即 1001，防隐藏列布尔预言机）。

        语句超时由执行入口 ``execute_dataset`` 统一设置（DATASET_QUERY_TIMEOUT_MS，
        与 WS 推送 / Celery 报表同口径），视图层不再单独设置。
        """
        dataset = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}
        try:
            extra_filters = data.get("filters")
            if extra_filters:
                validate_filters(
                    dataset.bound_model,
                    extra_filters,
                    user_obj=request.user,
                    strict=str(dataset.field_permission_mode) == "strict",
                )
            max_rows = None
            max_rows_raw = data.get("max_rows")
            if max_rows_raw is not None:
                # 只接受真正的整数：bool 是 int 子类（True 会变成 1），字符串/浮点
                # 属契约错误，统一 400 而不是静默强转
                if isinstance(max_rows_raw, bool) or not isinstance(max_rows_raw, int):
                    raise ValidationError(_("max_rows must be a non-negative integer"))
                max_rows = max_rows_raw
                if max_rows < 0:
                    raise ValidationError(_("max_rows must be a non-negative integer"))
            count_only_raw = data.get("count_only")
            try:
                count_only = parse_bool(count_only_raw) if count_only_raw is not None else False
            except ValueError:
                raise ValidationError({"count_only": _("Invalid boolean value")}) from None
            result = execute_dataset(
                dataset,
                request.user,
                count_only=count_only,
                extra_filters=extra_filters or None,
                max_rows=max_rows,
            )
        except ValidationError as exc:
            return ApiResponse(code=1001, detail="; ".join(exc.messages), status_code=status.HTTP_400_BAD_REQUEST)
        return ApiResponse(data=result)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="aggregate")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def aggregate(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """聚合序列

        图表数据源：group_by + metric(+value_field) + date_trunc

        ``filters``：请求级行过滤（卡片联动），与数据集定义 filters 叠加，
        校验口径同 ``execute``（``validate_filters``：字段白名单 + op 白名单 + 类型
        + 浏览者字段权限收敛）。语句超时同样由执行入口统一设置。
        """
        dataset = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}
        try:
            extra_filters = data.get("filters")
            if extra_filters:
                validate_filters(
                    dataset.bound_model,
                    extra_filters,
                    user_obj=request.user,
                    strict=str(dataset.field_permission_mode) == "strict",
                )
            result = aggregate_dataset(
                dataset,
                request.user,
                group_by=data.get("group_by"),
                metric=data.get("metric", "count"),
                date_trunc=data.get("date_trunc"),
                value_field=data.get("value_field"),
                extra_filters=extra_filters or None,
            )
        except ValidationError as exc:
            return ApiResponse(code=1001, detail="; ".join(exc.messages), status_code=status.HTTP_400_BAD_REQUEST)
        return ApiResponse(data=result)


class DashboardViewSet(ImpactPreviewAction, BaseModelSet):
    """仪表盘"""

    queryset = Dashboard.objects.all()
    serializer_class = DashboardSerializer
    ordering = ["-created_time"]
    # 同 Dataset：可见性语义替代行级数据权限
    filter_backends = [DjangoFilterBackend, OrderingFilter]

    def get_queryset(self) -> Any:
        # 同 Dataset：可见性判定单源在 dataset.models.visibility
        return visible_queryset(super().get_queryset(), self.request.user)

    def perform_create(self, serializer: Any) -> None:
        serializer.save(creator=self.request.user, modifier=self.request.user)

    def _ownership_guard(self, instance: Any) -> Any:
        user = self.request.user
        if instance and not getattr(user, "is_superuser", False) and instance.creator_id != user.pk:
            # 共享仪表盘对非创建者只读
            return ApiResponse(code=1003, detail=_("Only the creator can modify a dashboard"))
        return None

    def update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        guarded = self._ownership_guard(serializer.instance)
        if guarded:
            return guarded
        self.perform_update(serializer)
        return ApiResponse(data=serializer.data)

    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        instance = self.get_object()
        guarded = self._ownership_guard(instance)
        if guarded:
            return guarded
        return super().destroy(request, *args, **kwargs)

    def get_batch_destroy_queryset(self, queryset: Any) -> Any:
        # 与单条 destroy 同口径：共享仪表盘对非创建者只读
        if getattr(self.request.user, "is_superuser", False):
            return queryset
        return queryset.filter(creator=self.request.user)
