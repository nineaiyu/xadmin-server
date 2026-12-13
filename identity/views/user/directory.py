#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""通讯录（组织人员名录，只读）：按部门/岗位浏览在用用户。

- 只读：仅 list（含 search-columns/search-fields 元数据），无写动作；
- 数据权限随全局 BaseDataPermissionFilter 生效（调用者看不到的用户不在名录中）；
- 按部门浏览含全部下级部门（点上级部门看到整棵子树的成员，符合名录浏览直觉）；
- 岗位维度筛选与审批人解析同口径：仅启用且未删除岗位的在岗用户
  （M2M join 不经过默认管理器，需显式过滤软删除——见 approval/conditions.py 同款注释）。
"""

from typing import Any

from django.db.models import Q
from django_filters import rest_framework as filters

from common.core.filter import BaseFilterSet
from common.core.modelset import OnlyListModelSet
from common.core.pagination import DynamicPageNumber
from identity.models import DeptInfo, UserInfo
from identity.serializers.directory import DirectorySerializer
from system.services.tag_filters import TagChoiceFilter, TagFilterBackend, TagFilterMixin


class DirectoryFilter(TagFilterMixin, BaseFilterSet):
    keyword = filters.CharFilter(method="filter_keyword")
    # 显式声明：django-filter 只收集本类命名空间里的声明过滤字段（mixin 的 tag 不计入
    # declared_filters，Meta.fields 含 tag 会报 non-model field）
    tag = TagChoiceFilter()
    dept = filters.UUIDFilter(method="filter_dept")

    class Meta:
        model = UserInfo
        fields = ["posts", "gender", "tag"]

    def filter_keyword(self, queryset: Any, name: Any, value: Any) -> Any:
        value = str(value or "").strip()
        if not value:
            return queryset
        return queryset.filter(
            Q(username__icontains=value)
            | Q(nickname__icontains=value)
            | Q(email__icontains=value)
            | Q(phone__icontains=value)
        )

    def filter_dept(self, queryset: Any, name: Any, value: Any) -> Any:
        """按部门浏览：含全部下级部门（点上级部门看到整棵子树的成员）。

        部门树缓存结果含自身 + 后代；非法/不存在的部门主键由 UUIDFilter 前置拦截。
        """
        if not value:
            return queryset
        return queryset.filter(dept__in=DeptInfo.recursion_dept_info(dept_id=value))


class DirectoryViewSet(OnlyListModelSet):
    """通讯录"""

    queryset = UserInfo.objects.filter(is_active=True)
    serializer_class = DirectorySerializer
    pagination_class = DynamicPageNumber(1000)
    ordering_fields = ["username", "date_joined", "last_login"]
    filterset_class = DirectoryFilter
    # 标签筛选与用户管理同口径：?tag=<名称|主键>（逗号/多值 AND）
    extra_filter_class = [TagFilterBackend]
