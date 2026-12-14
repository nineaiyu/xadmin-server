#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : message
# author : ly_13
# date : 9/15/2024
from typing import Any

from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action

from common.core.filter import BaseFilterSet, PkMultipleFilter
from common.core.modelset import BaseModelSet, ListDeleteModelSet, RecycleBinAction
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from notifications.models import MessageContent, MessageUserRead
from notifications.serializers.message import (
    AnnouncementSerializer,
    NoticeMessageSerializer,
    NoticePublishSerializer,
    NoticeUserReadMessageSerializer,
    NoticeUserReadStateSerializer,
)


class NoticeMessageFilter(BaseFilterSet):
    message = filters.CharFilter(field_name="message", lookup_expr="icontains")
    title = filters.CharFilter(field_name="title", lookup_expr="icontains")

    class Meta:
        model = MessageContent
        fields = ["pk", "title", "message", "notice_type", "level", "publish"]


class NoticeMessageViewSet(RecycleBinAction, BaseModelSet):
    """消息通知"""

    queryset = MessageContent.objects.all()
    serializer_class = NoticeMessageSerializer

    ordering_fields = ["updated_time", "created_time"]
    filterset_class = NoticeMessageFilter

    @extend_schema(
        request=NoticePublishSerializer,
        responses=get_default_response_schema(),
    )
    @action(methods=["patch"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def publish(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """修改{cls}状态"""
        serializer = NoticePublishSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance: MessageContent = self.get_object()
        instance.publish = serializer.validated_data["publish"]
        instance.modifier = request.user
        instance.save(update_fields=["publish", "modifier"])
        return ApiResponse()

    @action(methods=["post"], detail=False)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def announcement(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """添加{cls}公告"""
        self.serializer_class = AnnouncementSerializer
        return super().create(request, *args, **kwargs)


class NoticeUserReadMessageFilter(BaseFilterSet):
    message = filters.CharFilter(field_name="notice__message", lookup_expr="icontains", label="Message")
    title = filters.CharFilter(field_name="notice__title", lookup_expr="icontains")
    username = filters.CharFilter(field_name="owner__username")
    notice_id = filters.NumberFilter(field_name="notice__pk")
    notice_type = filters.ChoiceFilter(field_name="notice__notice_type", choices=MessageContent.NoticeChoices.choices)
    level = filters.MultipleChoiceFilter(field_name="notice__level", choices=MessageContent.LevelChoices)
    owner_id = PkMultipleFilter(input_type="api-search-user")

    class Meta:
        model = MessageUserRead
        fields = ["notice_id", "title", "username", "owner_id", "notice_type", "unread", "level", "message"]


class NoticeUserReadMessageViewSet(ListDeleteModelSet):
    """已读消息公告"""

    queryset = MessageUserRead.objects.all()
    serializer_class = NoticeUserReadMessageSerializer
    choices_models = [MessageContent]
    ordering_fields = ["updated_time", "created_time"]
    filterset_class = NoticeUserReadMessageFilter
    # notice_info 是嵌套序列化器（source=notice），自动 prefetch 推断只覆盖 RelatedField，
    # 不显式 select_related 时每行回表取一次消息正文（N+1）
    select_related_fields = ("notice", "owner")

    @extend_schema(request=None, responses=get_default_response_schema())
    @action(methods=["patch"], detail=False, url_path="all-read")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def all_read(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """私信全部标记为已读

        只处理当前筛选结果；公告族不持久化已读，不在此列。
        作用域与列表可见域同一口径：本列表对管理员展示全部接收记录，若一律按
        本人过滤，「全部已读」在管理页点了等于没点。因此超管作用于列表可见行，
        其余用户仍只回写自己——权限码被授予普通角色时，行级数据范围不等于
        「可代他人标记已读」的写授权。
        """
        queryset = self.filter_queryset(self.get_queryset()).filter(
            unread=True,
            notice__notice_type__in=MessageContent.get_user_choices(),
        )
        if not getattr(request.user, "is_superuser", False):
            queryset = queryset.filter(owner=request.user)
        from django.utils import timezone

        updated = queryset.update(unread=False, modifier=request.user, updated_time=timezone.now())
        from notifications.views.user_site_msg import invalidate_unread_summary

        # 他人未读汇总为 30s 短缓存（与列表角标同源），代他人标记后最多滞后 TTL
        invalidate_unread_summary(request.user)
        return ApiResponse(
            data={"updated": updated},
            detail=_("Marked {} message(s) as read").format(updated),
        )

    @extend_schema(
        request=NoticeUserReadStateSerializer,
        responses=get_default_response_schema(),
    )
    @action(methods=["patch"], detail=True)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def state(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """修改{cls}状态"""
        serializer = NoticeUserReadStateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = self.get_object()
        # 两类消息的 state 语义相反：用户类消息的已读状态可回写（unread 开关，可再置未读）；
        # 公告类不持久化阅读状态——state 表示「从我的列表移除」，故直接删行。勿合并两分支。
        if instance.notice.notice_type in MessageContent.get_user_choices():
            instance.unread = serializer.validated_data["unread"]
            instance.modifier = request.user
            instance.save(update_fields=["unread", "modifier"])
        if instance.notice.notice_type in MessageContent.get_notice_choices():
            instance.delete()
        from notifications.views.user_site_msg import invalidate_unread_summary

        invalidate_unread_summary(request.user)
        return ApiResponse()
