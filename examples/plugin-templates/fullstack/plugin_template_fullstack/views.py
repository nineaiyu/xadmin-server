#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件视图：与业务 app 同口径的 CRUD ViewSet。

要点：

- 继承 ``BaseModelSet``：一次拿到增删改查 + ``search-fields`` / ``search-columns``
  元数据端点（前端 RePlusPage 依赖它们装配搜索区与列表列）；
- 视图类 docstring 首行 = 菜单显示名（权限点同步取它做 ``MenuMeta.title``），
  详细说明下沉到空行之后、控制在 24 字以内；
- ``filterset_class`` 声明搜索字段与 ``Meta.fields``（``fields`` 第 1 项即搜索区首字段）；
- 新增 action 后同步 ``seeds/menu.json`` 权限点，否则非超管恒 403。
"""

from django_filters import rest_framework as filters

from common.plugin_sdk import BaseFilterSet, BaseModelSet, DynamicPageNumber
from plugin_template_fullstack.models import PluginNote
from plugin_template_fullstack.serializers import PluginNoteSerializer


class PluginNoteFilter(BaseFilterSet):
    title = filters.CharFilter(field_name="title", lookup_expr="icontains")

    class Meta:
        model = PluginNote
        fields = ["title", "is_active", "created_time"]


class PluginNoteViewSet(BaseModelSet):
    """插件便签"""

    queryset = PluginNote.objects.all()
    serializer_class = PluginNoteSerializer
    filterset_class = PluginNoteFilter
    ordering_fields = ["created_time", "title"]  # 表头排序声明面（未声明不下发 sortable）
    pagination_class = DynamicPageNumber(1000)
