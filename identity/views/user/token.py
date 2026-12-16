#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""个人访问令牌（PAT）管理视图：个人凭证个人管。

- 取值域严格个人：任何用户（含超管）只见本人凭证，无管理员代管（登记边界）；
- 路由挂在 PERMISSION_WHITE_URL（个人安全操作，无需菜单权限，同 MFA 口径），
  但仍需登录（认证链生效）。
- 调用审计不新增埋点表：OperationLog 记录 PAT 请求时写入凭证标识（auth_type=pat +
  token_pk，见 packages/xadmin-common/common/core/middleware.py），logs/stats 按 token_pk 精确归集；
  升级前（无 token_pk）的历史日志无法归属到具体凭证，不计入并在前端标注。
"""

from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as dj_filters
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter

from common.core.modelset import BaseModelSet
from common.core.response import API_SUCCESS_CODE, ApiResponse
from common.swagger.utils import get_default_response_schema
from identity.models.token import PersonalAccessToken
from identity.serializers.token import PersonalAccessTokenSerializer
from identity.utils.pat_scope import scope_options_for_user

# 调用统计回看窗口（近 7 天）
PAT_STATS_WINDOW_DAYS = 7


def _parse_window_bound(value: Any) -> Any:
    """时间窗入参（ISO8601）→ aware datetime；空值返回 None，非法格式 400。

    非法格式若原样下发会给 ``filter(created_time__gte=<str>)`` 留一个取值期才爆的
    地雷（DjangoValidationError 不是 DRF 异常 → 500），这里前置收敛为参数错误。
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    parsed = parse_datetime(raw)
    if parsed is None:
        raise ValidationError({"detail": _("Invalid parameter format")})
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


class PersonalAccessTokenFilter(dj_filters.FilterSet):
    """列表过滤：名称/前缀模糊 + 启用状态精确 + 创建时间范围。

    个人取值域由 get_queryset 收口为本人，过滤只做展示层收敛；
    search-fields 元数据由该 FilterSet 自动派生。
    """

    name = dj_filters.CharFilter(field_name="name", lookup_expr="icontains")
    token_prefix = dj_filters.CharFilter(field_name="token_prefix", lookup_expr="icontains")
    created_time = dj_filters.DateTimeFromToRangeFilter()

    class Meta:
        model = PersonalAccessToken
        fields = ["name", "token_prefix", "is_active", "created_time"]


class PersonalAccessTokenViewSet(BaseModelSet):
    """个人访问令牌"""

    queryset = PersonalAccessToken.objects.all()
    serializer_class = PersonalAccessTokenSerializer
    filterset_class = PersonalAccessTokenFilter
    # PAT 是个人凭证：剥离默认数据权限过滤（默认拒绝会让本人凭证不可见），
    # 仅保留字段过滤与排序；取值域由 get_queryset 收口为本人
    filter_backends = (dj_filters.DjangoFilterBackend, OrderingFilter)
    ordering = ["-created_time"]
    ordering_fields = ["created_time", "last_used_time", "expired_at"]

    def get_queryset(self) -> Any:
        # 严格个人取值域：含超管在内都只看本人凭证
        return self.queryset.filter(creator=self.request.user)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=True, url_path="logs")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def logs(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """凭证调用记录

        精确口径：按凭证标识 token_pk 归集
        """
        from audit.serializers.log import OperationLogSerializer  # 审计域序列化器，调用期惰性

        token = self.get_object()  # 取值域保护：他人凭证 404
        queryset = self._call_log_queryset(request, token)
        page = self.paginate_queryset(queryset)
        if page is not None:
            data = self.get_paginated_response(OperationLogSerializer(page, many=True).data).data
        else:
            data = {"total": queryset.count(), "results": OperationLogSerializer(queryset, many=True).data}
        return ApiResponse(data=data)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="scope-options")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def scope_options(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """当前用户可授权的接口范围

        按菜单分组，供令牌接口范围勾选

        口径 = 请求鉴权同源的权限菜单 × 本人角色（超管为全部启用的权限菜单）；
        条目为锚定正则（如 ``GET ^/api/identity/user/?$``），只放行勾选的那一个接口。
        """
        return ApiResponse(data=scope_options_for_user(request.user))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=True, url_path="stats")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def stats(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """调用统计

        近 7 天调用数 / 失败数 / 末次调用时间，按凭证精确归集
        """
        token = self.get_object()
        queryset = self._call_log_queryset(
            request, token, since=timezone.now() - timezone.timedelta(days=PAT_STATS_WINDOW_DAYS)
        )
        total = queryset.count()
        failed = queryset.exclude(status_code=API_SUCCESS_CODE).count()
        return ApiResponse(
            data={
                "total": total,
                "failed": failed,
                "window_days": PAT_STATS_WINDOW_DAYS,
                "last_used_time": token.last_used_time,
            }
        )

    @staticmethod
    def _call_log_queryset(request: Any, token: Any, since: Any = None) -> Any:
        """凭证调用日志按时间窗/路径过滤（精确口径：token_pk 命中即该凭证的调用）。

        只按 token_pk 过滤：凭证与日志归属同一属主，且 token_pk 唯一定位凭证；
        token_pk 为空的历史行（升级前写入）天然不计入任一凭证。
        """
        from audit.contracts import OperationLog

        queryset = OperationLog.objects.filter(token_pk=token.pk)
        params = request.query_params
        if since is not None:
            queryset = queryset.filter(created_time__gte=since)
        # 时间窗入参显式解析：直接把原始字符串交给 filter 会在取值时抛
        # DjangoValidationError（DRF 不认 → 500），非法格式按 400 参数错误返回
        start = _parse_window_bound(params.get("start"))
        if start is not None:
            queryset = queryset.filter(created_time__gte=start)
        end = _parse_window_bound(params.get("end"))
        if end is not None:
            queryset = queryset.filter(created_time__lte=end)
        if params.get("path"):
            queryset = queryset.filter(path__icontains=params["path"])
        return queryset.order_by("-created_time")
