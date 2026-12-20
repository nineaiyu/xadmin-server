#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : role
# author : ly_13
# date : 6/19/2023
from typing import Any

from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError

from common.core.approval import ApprovalRequired
from common.core.filter import BaseFilterSet
from common.core.modelset import (
    BaseModelSet,
    BatchPartialUpdateAction,
    ImpactPreviewAction,
    ImportExportDataAction,
    RecycleBinAction,
    RelationCountMixin,
)
from common.utils import get_logger
from identity.builtin import BUILTIN_ROLE_CODES
from identity.models import UserRole
from identity.serializers.role import ListRoleSerializer, RoleSerializer
from system.contracts import RolePreviewAction

logger = get_logger(__name__)


class RoleFilter(BaseFilterSet):
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")
    code = filters.CharFilter(field_name="code", lookup_expr="icontains")

    class Meta:
        model = UserRole
        fields = ["name", "code", "is_active", "description", "builtin"]


class RoleViewSet(
    BatchPartialUpdateAction,
    RecycleBinAction,
    RelationCountMixin,
    BaseModelSet,
    ImpactPreviewAction,
    ImportExportDataAction,
    RolePreviewAction,
):
    """角色"""

    # 批量更新白名单：批量启停用
    batch_update_fields = ("is_active",)

    # 声明式权限码：覆盖本视图有独立权限点的 action（以 identity/seeds/menu.json 为准）；
    # update（PUT）/ import_*/export_*（parent_fallback 回退 list/create）/ search_* 不写入，
    # 继续走 URL 权限点匹配轨道
    permission_map: dict[str, str | tuple[str, ...]] = {
        "list": "list:SystemRole",
        "create": "create:SystemRole",
        "retrieve": "retrieve:SystemRole",
        "partial_update": "partialUpdate:SystemRole",
        "destroy": "destroy:SystemRole",
        "batch_destroy": "batchDestroy:SystemRole",
        "batch_update": "batchUpdate:SystemRole",
        "impact": "impact:SystemRole",
        "preview": "preview:SystemRole",
        "recycle": "recycleList:SystemRole",
        "recycle_restore": "recycleRestore:SystemRole",
        "recycle_purge": "recyclePurge:SystemRole",
    }

    queryset = UserRole.objects.all()
    serializer_class = RoleSerializer
    list_serializer_class = ListRoleSerializer
    ordering_fields = ["updated_time", "name", "created_time"]
    filterset_class = RoleFilter

    def get_queryset(self) -> Any:
        # 内置角色（builtin）禁止删除：代码与治理配置按 code 引用，误删会让
        # 审批人角色等配置凭空失效（同内置字典 is_locked 保护口径）；批量删除
        # 同样基于 get_queryset 收口（batch_destroy 走 get_queryset，单删被拦
        # 而批删放行会让内置角色可被软删，两个入口必须同口径）
        if self.action in ("destroy", "batch_destroy"):
            return super().get_queryset().exclude(code__in=BUILTIN_ROLE_CODES)
        return super().get_queryset()

    def optimize_queryset(self, queryset: Any) -> Any:
        """详情/导出预取字段授权与只读关系，消除逐行查询 FieldPermission 的 N+1。"""
        queryset = super().optimize_queryset(queryset)
        if getattr(self, "action", None) in ("retrieve", "export_data") and hasattr(queryset, "prefetch_related"):
            queryset = queryset.prefetch_related("fieldpermission_set__field", "fieldpermission_set__readonly_field")
        return queryset

    def get_recycle_purge_queryset(self, pks: Any) -> Any:
        # 回收站物理清除走 all_objects：显式排除内置角色
        return super().get_recycle_purge_queryset(pks).exclude(code__in=BUILTIN_ROLE_CODES)

    def perform_update(self, serializer: Any) -> None:
        """内置角色只允许改展示信息：code/is_active 会击穿按 code 引用的治理配置。

        与删除保护同口径（内置角色不可删），写入口也需收口：
        改 code 会让审批人角色等配置凭空失效，停用会让内置治理角色失去授权。
        批量更新逐项调用本方法，因此同一处即可覆盖单条与批量两个入口。
        """
        instance = serializer.instance
        if instance is not None and instance.code in BUILTIN_ROLE_CODES:
            blocked = [name for name in ("code", "is_active") if name in serializer.validated_data]
            if blocked:
                raise ValidationError({"detail": _("Built-in role cannot be modified: {}").format(", ".join(blocked))})
        super().perform_update(serializer)

    @ApprovalRequired()
    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除{cls}数据

        高危：可经 APPROVAL_REQUIRED_PATHS 纳入审批。
        """
        return super().destroy(request, *args, **kwargs)

    @ApprovalRequired()
    @action(methods=["post"], detail=False, url_path="batch-destroy")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """批量删除{cls}（高危：与删除同口径纳入审批）"""
        return super().batch_destroy(request, *args, **kwargs)
