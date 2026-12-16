#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : message_user
# author : ly_13
# date : 9/15/2024
"""发布开关 / 已读状态 / 用户通知三处载荷与已读映射。

消息管理侧的写入序列化器在 ``message_notice``；此处只覆盖用户视角的
发布状态、已读状态、已读消息列表与用户通知列表，对外名字仍从
``notifications.serializers.message`` 导入。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from common.core.fields import DictChoiceField
from common.core.serializers import BaseModelSerializer
from notifications.models import MessageContent, MessageUserRead
from notifications.serializers.message_notice import NoticeMessageSerializer


class NoticePublishSerializer(serializers.Serializer):
    """公告发布状态切换载荷：布尔强校验（缺 key / 错型返回 400，不再落库异常）。"""

    publish = serializers.BooleanField(label=_("Publish"))


class NoticeUserReadStateSerializer(serializers.Serializer):
    """已读状态切换载荷：未传 unread 沿用既有口径（标记为未读）。"""

    unread = serializers.BooleanField(required=False, default=True, label=_("Unread"))


class NoticeUserReadMessageSerializer(BaseModelSerializer):
    class Meta:
        model = MessageUserRead
        fields = ["pk", "notice_info", "notice_type", "owner", "unread", "updated_time"]
        read_only_fields = [x.name for x in MessageUserRead._meta.fields]
        extra_kwargs = {"owner": {"attrs": ["pk", "username"], "read_only": True}}

    notice_type = serializers.CharField(source="notice.get_notice_type_display", read_only=True, label=_("Notice type"))

    notice_info = NoticeMessageSerializer(
        fields=["pk", "level", "title", "notice_type", "message_format", "message", "publish"],
        read_only=True,
        source="notice",
        label=_("Notice message"),
    )


def build_user_read_map(owner: Any, items: Any) -> dict[Any, tuple[bool, bool]]:
    """整页已读映射 ``{notice_pk: (有记录, 有未读记录)}``：一次查询，可跨序列化器实例复用。

    同一请求把多条消息列表分别序列化（如未读弹窗的「通知 / 公告」两档）时，
    各实例按自己的页各自查一次已读行；由调用方一次算好并在 context 里共享即可。
    """
    read_map: dict[Any, tuple[bool, bool]] = {}
    rows = MessageUserRead.objects.filter(owner=owner, notice_id__in=[item.pk for item in items]).values_list(
        "notice_id", "unread"
    )
    for notice_id, unread in rows:
        has_any_row, has_unread_row = read_map.get(notice_id, (False, False))
        read_map[notice_id] = (True, has_unread_row or unread)
    return read_map


class UserNoticeSerializer(BaseModelSerializer):
    ignore_field_permission = True

    # 同公告管理口径：级别字典化（用户通知页标题色/文案），只读资源
    level = DictChoiceField(
        dict_code="notice_level",
        fallback_choices=MessageContent.LevelChoices.choices,
        merge_fallback=True,
        read_only=True,
    )

    class Meta:
        model = MessageContent
        fields = ["pk", "level", "title", "message_format", "message", "created_time", "unread", "notice_type"]
        table_fields = ["pk", "title", "unread", "notice_type", "created_time"]
        read_only_fields = ["pk", "notice_user", "notice_type"]

    unread = serializers.SerializerMethodField(label=_("Unread"))

    @extend_schema_field(serializers.BooleanField)
    def get_unread(self, obj: Any) -> Any:
        # 整页一次查询当前用户的已读记录，查询数与消息条数解耦。
        # 语义与旧实现逐字段对齐（owner + notice 唯一，每条消息至多一行）：
        # - USER/SYSTEM：存在 unread=True 的记录 -> 未读；
        # - NOTICE/DEPT/ROLE：不存在任何记录 -> 未读（公告创建时不生成 read 行）。
        owner = self.context.get("request").user
        cache_key = f"_user_read_map_{owner.pk}"
        read_map = self.context.get(cache_key)
        if read_map is None:
            read_map = build_user_read_map(owner, self.get_page_instances(obj))
            self.context[cache_key] = read_map
        has_any_row, has_unread_row = read_map.get(obj.pk, (False, False))
        if obj.notice_type in MessageContent.get_user_choices():
            return has_unread_row
        elif obj.notice_type in MessageContent.get_notice_choices():
            return not has_any_row
        return True
