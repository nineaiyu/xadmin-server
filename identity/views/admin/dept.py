#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : dept
# author : ly_13
# date : 6/16/2023
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action

from common.core.approval import ApprovalRequired
from common.core.filter import BaseFilterSet
from common.core.modelset import BaseModelSet, BatchPartialUpdateAction, ImpactPreviewAction, ImportExportDataAction
from common.core.pagination import DynamicPageNumber
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from identity.models import DeptInfo, UserInfo
from identity.serializers.department import DeptManagerAssignSerializer, DeptSerializer
from identity.utils.dept_managers import assign_dept_managers
from system.contracts import AnnotateUserCountMixin, ChangeRolePermissionAction, DeptPreviewAction

logger = get_logger(__name__)


class DeptFilter(BaseFilterSet):
    pk = filters.UUIDFilter(field_name="id")
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")

    class Meta:
        model = DeptInfo
        fields = ["pk", "is_active", "code", "auto_bind", "leader", "name", "description"]


class DeptViewSet(
    AnnotateUserCountMixin,
    BatchPartialUpdateAction,
    BaseModelSet,
    ImpactPreviewAction,
    ChangeRolePermissionAction,
    DeptPreviewAction,
    ImportExportDataAction,
):
    """部门"""

    queryset = DeptInfo.objects.all()
    serializer_class = DeptSerializer
    # 批量更新白名单：批量启停用 / 改主管
    batch_update_fields = ("is_active", "leader")
    pagination_class = DynamicPageNumber(1000)
    ordering_fields = ["created_time", "rank"]
    filterset_class = DeptFilter
    # 声明式权限码：覆盖本视图有独立权限点的 action（以 identity/seeds/menu.json 为准）。
    # 未写入的 action 继续走 URL 权限点匹配轨道：
    # - update（PUT）/ search_columns / search_fields：无独立权限码；
    # - user_options：shared_list 语义，与 list 同口径；
    # - import/export 系列：parent_fallback 语义，声明后会改变 request.user.menu 与字段权限上下文。
    permission_map: dict[str, str | tuple[str, ...]] = {
        "list": "list:SystemDept",
        "create": "create:SystemDept",
        "retrieve": "retrieve:SystemDept",
        "partial_update": "partialUpdate:SystemDept",
        "destroy": "destroy:SystemDept",
        "batch_destroy": "batchDestroy:SystemDept",
        "batch_update": "batchUpdate:SystemDept",
        "impact": "impact:SystemDept",
        "empower": "empower:SystemDept",
        "preview": "preview:SystemDept",
        "assign_managers": "assignManagers:SystemDept",
        "managed": "managed:SystemDept",
    }

    @ApprovalRequired()
    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除{cls}数据

        高危：可经 APPROVAL_REQUIRED_PATHS 纳入审批。
        """
        return super().destroy(request, *args, **kwargs)

    def assert_can_change_permissions(self, instance: Any) -> None:
        """角色/数据权限分配目标校验：部门无对象级差异，按权限点收敛。

        显式空覆写（非静默漏写）：部门域没有「超管部门 / 内置部门」的对象级
        保护语义，任何持 empower 权限点的管理员本就可管理全部部门的授权；
        宿主覆写对账守护测试要求每个混入方显式决策（见
        tests/unit/system/test_modelset_permission_hook.py）。
        """

    @ApprovalRequired()
    @action(methods=["post"], detail=False, url_path="batch-destroy")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def batch_destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """批量删除{cls}（高危：与删除同口径纳入审批）"""
        return super().batch_destroy(request, *args, **kwargs)

    @extend_schema(request=DeptManagerAssignSerializer, responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="assign-managers")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def assign_managers(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """部门管理员任命

        `{add, remove}` 增量变更（幂等）

        任命同时装配预置角色与用户级数据权限规则（解任按「不再管理任何部门」回收），
        唯一写口；管理员清单随响应回显。
        """
        dept = self.get_object()
        serializer = DeptManagerAssignSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            managers = assign_dept_managers(
                dept,
                add_pks=serializer.validated_data.get("add") or [],
                remove_pks=serializer.validated_data.get("remove") or [],
                operator=request.user,
            )
        except (DjangoValidationError, ValueError, TypeError):
            # 非法主键形态：按可读参数错误返回（不落 500）
            return ApiResponse(code=1001, detail=_("Invalid manager id"))
        return ApiResponse(data={"managers": managers}, detail=_("Managers updated"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="user-options")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def user_options(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """管理员候选

        按关键字搜索在用用户（≤20 条，仅 pk/用户名/昵称）

        与选人控件同源（identity/utils/user_options.py）；权限与 list 同口径
        （框架 shared_list 注册表，无需新增权限点）。
        """
        from identity.utils.user_options import search_user_options

        data = search_user_options(
            keyword=request.query_params.get("keyword", ""),
            pks=request.query_params.get("pks", ""),
            user=request.user,
        )
        return ApiResponse(data=data)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=False, url_path="managed")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def managed(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """我的管辖

        当前用户任管理员的部门（含全部下级）与成员统计（恒定本人范围，只读）

        部门行附带主管（leader）与管理员清单（managers，含共管同事），供管辖页
        直接展示联系人；user_count 为直属在册成员数（未删除、含停用），与成员
        预览/用户管理按部门筛选的列表展示同口径；总体在册成员数在顶层 user_count。
        """
        direct_pks = list(request.user.managed_depts.filter(is_active=True).values_list("pk", flat=True))
        tree_pks = [str(pk) for pk in DeptInfo.dept_tree_pks(direct_pks)] if direct_pks else []
        rows = (
            DeptInfo.objects.filter(pk__in=tree_pks, is_active=True)
            # 注解走 JOIN 不经软删除管理器，须显式排除已删除用户，与顶层 user_count
            # （默认管理器已滤软删除）及成员列表展示保持同一口径
            .annotate(member_count=Count("dept_query", filter=Q(dept_query__deleted_at__isnull=True)))
            .select_related("leader")
            .prefetch_related("managers")
            .order_by("rank", "name")
        )
        direct_set = {str(pk) for pk in direct_pks}

        def user_ref(user: Any) -> Any:
            return {"pk": user.pk, "nickname": user.nickname, "username": user.username}

        depts = [
            {
                "pk": row.pk,
                "name": row.name,
                "code": row.code,
                "parent_id": row.parent_id,
                "user_count": row.member_count,
                "is_direct": str(row.pk) in direct_set,
                "leader": user_ref(row.leader) if row.leader else None,
                "managers": [user_ref(m) for m in row.managers.all()],
            }
            for row in rows
        ]
        # 与部门行 member_count 同口径：未删除成员（默认管理器已滤软删除，含停用），
        # 与成员预览/用户管理按部门筛选列表实际展示一致；各直属计数之和即此总数
        user_count = UserInfo.objects.filter(dept__in=tree_pks).count() if tree_pks else 0
        direct_count = sum(1 for item in depts if item["is_direct"])
        return ApiResponse(
            data={
                "depts": depts,
                "dept_count": len(depts),
                "direct_count": direct_count,
                "sub_count": len(depts) - direct_count,
                "user_count": user_count,
            }
        )
