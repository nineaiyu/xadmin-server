#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""通用标签中心序列化器：标签 CRUD + 可打标对象的只读 tags 字段。"""

import re
from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.core.fields import ColorField
from common.core.response.validation import trim_required
from common.core.serializers import BaseModelSerializer
from system.models.tag import TAGGABLE_MODELS, Tag
from task.contracts import DisplayRelatedField

#: 标签颜色白名单（Element Plus 语义色 + 自定义十六进制，前端渲染 tag 用）
COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"


class TagSerializer(BaseModelSerializer):
    """标签定义：名称唯一 + 颜色 + 使用计数（列表标注，删除保护的数据面）。"""

    creator = DisplayRelatedField(
        read_only=True, allow_null=True, label=_("Creator"), label_builder=lambda v: v.username
    )
    # 显式 ColorField（input_type=color）：元数据表单据此渲染颜色选择器；
    # 落到默认 CharField 会退化为普通文本输入（值仍按下方 validate_color 校验）
    color = ColorField(required=False, allow_blank=True, max_length=16, label=_("Color"))
    usage_count = serializers.SerializerMethodField(label=_("Usage count"))

    class Meta:
        model = Tag
        fields = [
            "pk",
            "name",
            "color",
            "builtin",
            "remark",
            "creator",
            "created_time",
            "updated_time",
            "usage_count",
        ]
        table_fields = ["name", "color", "usage_count", "builtin", "remark", "updated_time"]
        # builtin 由内置同步机制（system/builtin.py）维护，API 写路径不可篡改
        read_only_fields = ["pk", "builtin"]

    def get_usage_count(self, obj: Any) -> int:
        annotated = getattr(obj, "usage_count", None)
        if annotated is not None:
            return int(annotated)
        typed_value: int = obj.tagged_items.count()
        return typed_value

    def validate_name(self, value: Any) -> Any:
        return trim_required(value, _("Tag name is required"))

    def validate_color(self, value: Any) -> Any:
        color = (value or "").strip()
        if color and not re.match(COLOR_PATTERN, color):
            raise serializers.ValidationError(_("Color must be a hex value like #409EFF"))
        return color


class TagAssignSerializer(serializers.Serializer):
    """单对象打标（全量替换语义）：``{resource, pk, tags: [tag_pk]}``。"""

    resource = serializers.CharField(max_length=128)
    pk = serializers.CharField(max_length=64)
    tags = serializers.ListField(child=serializers.CharField(max_length=64), required=False, default=list)

    def validate_resource(self, value: Any) -> Any:
        key = (value or "").strip().lower()
        if key not in TAGGABLE_MODELS:
            raise serializers.ValidationError(_("The object type cannot be tagged"))
        return key


class TagBatchAssignSerializer(TagAssignSerializer):
    """批量打标：``{resource, pks: [...], tags: [...], mode: replace|add|remove}``。"""

    # 批量入口必须有上限：逐对象校验/写入不能让单请求无限放大
    pks = serializers.ListField(child=serializers.CharField(max_length=64), allow_empty=False, max_length=200)
    pk = serializers.CharField(max_length=64, required=False, allow_blank=True)
    mode = serializers.ChoiceField(choices=("replace", "add", "remove"), required=False, default="add")


class TaggedObjectSerializerMixin:
    """可打标对象的序列化器混入：只读 ``tags`` 字段（列表/详情通用）。

    依赖视图声明 ``prefetch_related_fields = ("tagged_items__tag",)`` 消除 N+1。
    """

    def get_tags(self, obj: Any) -> list[Any]:
        from system.services.tags import tags_for_instance

        return tags_for_instance(obj)
