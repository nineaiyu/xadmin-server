#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : permission
# author : ly_13
# date : 6/16/2023
from typing import Any

from django.db.models import Count, Q
from django_filters import rest_framework as filters
from rest_framework.decorators import action

from common.core.approval import ApprovalRequired
from common.core.filter import BaseFilterSet
from common.core.modelset import BaseModelSet, ImpactPreviewAction, ImportExportDataAction, RecycleBinAction
from common.utils import get_logger
from system.models import DataPermission
from system.serializers.permission import DataPermissionSerializer

logger = get_logger(__name__)


class DataPermissionFilter(BaseFilterSet):
    pk = filters.UUIDFilter(field_name="id")
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")

    class Meta:
        model = DataPermission
        fields = ["pk", "name", "mode_type", "is_active", "description"]


class DataPermissionViewSet(BaseModelSet, ImportExportDataAction, RecycleBinAction, ImpactPreviewAction):
    """数据权限"""

    # 声明式权限码：覆盖本视图有独立权限点的 action（以 system/seeds/menu.json 为准）；
    # update（PUT）/ import_*/export_*（parent_fallback 回退 list/create）/ search_* 不写入，
    # 继续走 URL 权限点匹配轨道
    permission_map: dict[str, str | tuple[str, ...]] = {
        "list": "list:SystemDataPermission",
        "create": "create:SystemDataPermission",
        "retrieve": "retrieve:SystemDataPermission",
        "partial_update": "partialUpdate:SystemDataPermission",
        "destroy": "destroy:SystemDataPermission",
        "batch_destroy": "batchDestroy:SystemDataPermission",
        "impact": "impact:SystemDataPermission",
        "recycle": "recycleList:SystemDataPermission",
        "recycle_restore": "recycleRestore:SystemDataPermission",
        "recycle_purge": "recyclePurge:SystemDataPermission",
    }

    queryset = DataPermission.objects.all()
    serializer_class = DataPermissionSerializer
    ordering_fields = ["created_time"]
    filterset_class = DataPermissionFilter
    # menu 关联字段输出 meta__title：按行 × 绑定菜单逐次查 meta 是主要 N+1；
    # userrole_set 供序列化器反查绑定角色，避免逐行查询
    prefetch_related_fields = ("menu__meta", "userrole_set")

    @ApprovalRequired()
    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除{cls}数据

        高危：行为变更立即影响被授权用户可见数据，可经 APPROVAL_REQUIRED_PATHS 纳入审批。
        """
        return super().destroy(request, *args, **kwargs)

    @ApprovalRequired()
    @action(methods=["post"], detail=False, url_path="batch-destroy")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """批量删除{cls}（高危：与删除同口径纳入审批）"""
        return super().batch_destroy(request, *args, **kwargs)

    @ApprovalRequired()
    @action(methods=["delete"], detail=False, url_path="recycle/purge")  # type: ignore[untyped-decorator]
    def recycle_purge(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """物理清除{cls}回收站数据

        不可恢复的高危动作：与删除/批删同口径纳入审批，避免硬删绕过审批。
        """
        return super().recycle_purge(request, *args, **kwargs)

    def get_queryset(self) -> Any:
        queryset = super().get_queryset()
        if self.action in ("list", "export_data"):
            # 列表页展示生效范围与分配对象统计：注解计数避免逐行 count()；
            # 多个关系注解会相互放大，统一 distinct=True 纠正
            # 聚合注解会清掉模型 Meta.ordering（分页器会告 UnorderedObjectListWarning），
            # 故显式补回排序：与 Meta 一致的时间倒序 + 主键兜底，保证翻页稳定
            queryset = queryset.annotate(
                scope_menu_count=Count("menu", distinct=True),
                scope_user_count=Count("userinfo", distinct=True, filter=Q(userinfo__deleted_at__isnull=True)),
                scope_dept_count=Count("deptinfo", distinct=True),
            ).order_by("-created_time", "-pk")
        return queryset
