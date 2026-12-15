#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin_server
# filename : operationlog
# author : ly_13
# date : 6/27/2023

from typing import Any

from django.db import models
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request

from audit.models import OperationLog
from audit.serializers.log import OperationLogListSerializer, OperationLogSerializer
from common.core.config import SysConfig
from common.core.filter import BaseFilterSet, ControlledLookupFilterBackend, IPAddressSearchFilter, PkMultipleFilter
from common.core.modelset import DetailAction, OnlyExportDataAction, OnlyListModelSet
from common.core.pagination import KeysetPageNumber
from common.core.permission import get_user_permission_codes
from common.core.permission_meta import shared_list_action, shared_permissions
from common.core.response import API_SUCCESS_CODE, ApiResponse


class OperationLogFilter(BaseFilterSet):
    ipaddress = IPAddressSearchFilter(field_name="ipaddress")
    system = filters.CharFilter(field_name="system", lookup_expr="icontains")
    path = filters.CharFilter(field_name="path", lookup_expr="icontains")
    module = filters.CharFilter(field_name="module", lookup_expr="icontains")
    method = filters.CharFilter(field_name="method")
    # 行级变更历史：按对象主键精确回溯该行全部操作日志（中间件从 detail 路由
    # URL kwargs 提取 object_pk；模块维度可再用 module 过滤缩小范围）
    object_pk = filters.CharFilter(field_name="object_pk", lookup_expr="exact", label=_("Object pk"))
    path_exact = filters.CharFilter(field_name="path", lookup_expr="exact", label=_("Exact path"))
    response_code = filters.NumberFilter(field_name="response_code", label=_("Response code"))
    exec_time_min = filters.NumberFilter(field_name="exec_time", lookup_expr="gte", label=_("Exec time from"))
    exec_time_max = filters.NumberFilter(field_name="exec_time", lookup_expr="lte", label=_("Exec time to"))
    has_changes = filters.BooleanFilter(method="get_has_changes", label=_("Has field changes"))
    error_status = filters.BooleanFilter(method="get_error_status", label=_("Error status"))

    def get_error_status(self, queryset: Any, name: Any, value: Any) -> Any:
        # 成功口径 = 全平台 API 业务成功码（与 ApiResponse / 写日志侧同源）
        if value is True:
            # 未写入业务码的历史行与成功同档（与清理保留策略一致），不算错误
            return queryset.filter(status_code__isnull=False).exclude(status_code=API_SUCCESS_CODE)
        return queryset.filter(models.Q(status_code=API_SUCCESS_CODE) | models.Q(status_code__isnull=True))

    def get_has_changes(self, queryset: Any, name: Any, value: Any) -> Any:
        # 字段级审计 diff（AUDIT_DIFF_MODELS 白名单模型的 update 路径写入）
        if value is True:
            return queryset.exclude(changes__isnull=True).exclude(changes="")
        return queryset.filter(models.Q(changes__isnull=True) | models.Q(changes=""))

    # 自定义的搜索模板，需要前端同时添加 userinfo 类型
    creator_id = PkMultipleFilter(input_type="api-search-user")

    class Meta:
        model = OperationLog
        fields = [
            "request_uuid",
            "module",
            "ipaddress",
            "system",
            "creator_id",
            "status_code",
            "response_code",
            "method",
            "path",
            "path_exact",
            "object_pk",
            "exec_time_min",
            "exec_time_max",
            "has_changes",
            "created_time",
            "error_status",
        ]


@shared_permissions(
    path="api/audit/logs/operation",
    methods={
        "GET": (
            "list:SystemOperationLog",
            "changeHistory:SystemUser",
            "changeHistory:SystemDept",
            # 二开样板 demo 书籍页的变更历史（同一 path 的共享权限码）
            "changeHistory:DemoBook",
        ),
    },
)
class OperationLogViewSet(OnlyListModelSet, DetailAction, OnlyExportDataAction):
    """操作日志（只读 + 详情 + 导出）

    审计痕迹不可经 API 抹除：不提供删除 / 批量删除端点。凭证轮换、OAuth 授权、
    SCIM 审计与业务操作日志同表存储，删除能力等于允许灭迹；留存的收敛由
    ``manage.py log_archive``（归档水位驱动清理）在服务端统一执行。

    列表与详情分口径：列表行的大 JSON 字段（body / response_result）降为有界
    预览（``OperationLogListSerializer``，changes 保留全量供「变更历史」弹窗
    逐行渲染），retrieve / 导出经 ``serializer_class`` 返回——正文（body /
    response_result）读侧统一收敛：重脱敏 + 与列表同级的有界预览（列表/详情同口径），
    全站请求/响应正文不构成可批量拉取的出口。
    """

    queryset = OperationLog.objects.all()
    serializer_class = OperationLogSerializer
    pagination_class = KeysetPageNumber
    list_serializer_class = OperationLogListSerializer

    #: 全量日志浏览权限码；只有 ``changeHistory:<Model>`` 的用户按行回溯必须带 object_pk
    FULL_LOG_PERMISSION = "list:SystemOperationLog"

    def get_queryset(self) -> Any:
        """列表查询范围收口：变更历史权限不能退化为全表浏览。

        同一 ``api/audit/logs/operation`` 路径承载「操作日志列表」与各业务页的
        「变更历史」弹窗（``changeHistory:<Model>`` 共享权限码）。持有全量日志
        权限（或超管）可任意筛选；仅持变更历史权限时必须按 ``object_pk`` 精确
        回溯某一行，避免单码授权获得跨模块读取全表审计正文的能力。
        """
        queryset = super().get_queryset()
        if getattr(self, "action", None) != "list":
            return queryset
        user = getattr(self.request, "user", None)
        if not user or not getattr(user, "is_authenticated", False) or user.is_superuser:
            return queryset
        if self.FULL_LOG_PERMISSION in get_user_permission_codes(user, "GET"):
            return queryset
        if not self.request.query_params.get("object_pk"):
            raise PermissionDenied(
                _("Full operation log browsing requires the operation log permission; row history requires object_pk")
            )
        return queryset

    ordering_fields = ["created_time", "updated_time", "exec_time"]
    filterset_class = OperationLogFilter
    # API 查询能力试点：受控 lookup 透传（字段面 = OperationLogFilter 已声明字段；
    # 字段可见性 fail-closed）——集成排障常用 field__icontains / field__gte 类查询
    controlled_lookup = True
    extra_filter_class = [ControlledLookupFilterBackend]

    @shared_list_action(methods=["get"], detail=False, url_path="slow-threshold")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def slow_threshold(self, request: Request, *args: Any, **kwargs: Any) -> Any:
        """慢请求标红阈值

        SysConfig 单源；供本页无监控权限的查看者读取
        """
        return ApiResponse(data={"threshold": SysConfig.SLOW_REQUEST_THRESHOLD})
