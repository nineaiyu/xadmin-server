#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : message_notice
# author : ly_13
# date : 9/15/2024
"""站内信 / 公告消息序列化器（写入校验与附件绑定）。

收发人数统计由 ``NoticeCountMixin`` 提供；对外类型仍从
``notifications.serializers.message`` 导入。
"""

import os.path
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from common.core.fields import DictChoiceField
from common.core.filter import get_filter_queryset
from common.core.serializers import BaseModelSerializer
from file.contracts import UploadFile
from identity.contracts import UserInfo
from notifications.models import MessageContent
from notifications.serializers.message_counts import NoticeCountMixin

# Markdown 正文长度上限：入库前会中和 HTML（sanitize_markdown），长度校验防体积滥用
MAX_MARKDOWN_LENGTH = 100_000


class NoticeMessageSerializer(NoticeCountMixin, BaseModelSerializer):
    # 通知级别字典化（notice_level）：管理员可维护文案/颜色，默认项随种子下发
    # （value 本身即 el-text 类型色，color 作为前端渲染的首选色源）；
    # merge 保证字典未配置/项被清时回退模型枚举
    level = DictChoiceField(
        dict_code="notice_level",
        fallback_choices=MessageContent.LevelChoices.choices,
        merge_fallback=True,
    )

    class Meta:
        model = MessageContent
        fields = [
            "pk",
            "title",
            "level",
            "publish",
            "notice_type",
            "notice_user",
            "notice_dept",
            "notice_role",
            "notice_post",
            "message_format",
            "message",
            "created_time",
            "user_count",
            "read_user_count",
            "extra_json",
            "files",
            "deleted_at",
        ]

        table_fields = ["pk", "title", "notice_type", "read_user_count", "publish", "created_time"]
        extra_kwargs = {
            "extra_json": {"read_only": True},
            "deleted_at": {"read_only": True},
            "notice_user": {
                "attrs": ["pk", "username"],
                "many": True,
                "format": "{username}",
                "read_only": False,
                "input_type": "api-search-user",
                "queryset": UserInfo.objects,
            },
            "notice_dept": {"attrs": ["pk", "name"], "many": True, "format": "{name}", "input_type": "api-search-dept"},
            "notice_role": {"attrs": ["pk", "name"], "many": True, "format": "{name}", "input_type": "api-search-role"},
            "notice_post": {"attrs": ["pk", "name"], "many": True, "format": "{name}", "input_type": "api-search-post"},
        }

    files = serializers.JSONField(write_only=True, label=_("Uploaded attachments"))
    user_count = serializers.SerializerMethodField(read_only=True, label=_("User count"))
    read_user_count = serializers.SerializerMethodField(read_only=True, label=_("Read user count"))

    def _requested_format(self) -> Any:
        """本次写入的正文格式（对象形态 ``{value,label}`` 与标量均兼容）。

        - 新建未传：模型默认 ``html``；
        - 更新未传：沿用实例当前格式，消息正文按既有格式校验（避免把 Markdown
          公告的正文误当 HTML 净化）。
        """
        initial = getattr(self, "initial_data", None) or {}
        value = initial.get("message_format")
        if isinstance(value, dict):
            value = value.get("value")
        if value:
            return value
        if self.instance is not None:
            return self.instance.message_format
        return MessageContent.MessageFormat.HTML

    def validate_message(self, value: Any) -> Any:
        # 公告/站内信内容按格式分流：
        # - html：入库前按白名单净化（前端 NoticeShow 以 v-html 渲染，防存储型 XSS）；
        # - markdown：剥离源码中的 HTML 标签（保留 #/**/表格/围栏代码块），
        #   任何客户端渲染器都拿不到可执行标签，不再只依赖 Web 端 html:false。
        from common.utils.sanitize import sanitize_markdown, sanitize_rich_text

        if self._requested_format() == MessageContent.MessageFormat.MARKDOWN:
            if len(value or "") > MAX_MARKDOWN_LENGTH:
                raise ValidationError(_("The Markdown content is too long"))
            return sanitize_markdown(value)
        return sanitize_rich_text(value)

    def validate_notice_type(self, val: Any) -> Any:
        if self.request.method == "POST":
            if val == MessageContent.NoticeChoices.NOTICE:
                raise ValidationError(_("Parameter error. System announcement cannot be created"))
            if val == MessageContent.NoticeChoices.SYSTEM:
                # 系统通知由后端（SiteMessageUtil 经 ORM）生成、接收人由代码指定且创建后不可编辑，
                # 不开放经此接口手工创建，避免产出接收对象不受控又无法修正的记录
                raise ValidationError(_("Parameter error. System notification cannot be created"))
        return val

    def validate_files(self, value: Any) -> Any:
        # 前端仅提交「已上传文件路径字符串数组」（富文本编辑器收集的链接）；
        # 形状畸变（非数组 / 元素非字符串）会让路径解析拿到脏输入——字符串被逐字符
        # 拆分、对象直接 AttributeError（落 500）或误清空附件，统一按参数错误拒绝
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValidationError(_("The attachments must be a list of file paths"))
        return value

    def validate(self, attrs: Any) -> Any:
        # 格式创建后不可修改：同一份正文换格式会改变解释方式（HTML 源码按 Markdown
        # 渲染会丢排版，反之亦然），故编辑期直接拒绝而不是静默覆盖
        if self.instance is not None and self._requested_format() != self.instance.message_format:
            raise ValidationError({"message_format": _("The message format cannot be modified after creation")})

        notice_type = attrs.get("notice_type")

        if notice_type == MessageContent.NoticeChoices.ROLE:
            attrs.pop("notice_dept", None)
            attrs.pop("notice_user", None)
            attrs.pop("notice_post", None)
            if not attrs.get("notice_role"):
                raise ValidationError(_("The notice role cannot be null"))

        if notice_type == MessageContent.NoticeChoices.DEPT:
            attrs.pop("notice_user", None)
            attrs.pop("notice_role", None)
            attrs.pop("notice_post", None)
            if not attrs.get("notice_dept"):
                raise ValidationError(_("The notice department cannot be null"))

        if notice_type == MessageContent.NoticeChoices.POST:
            attrs.pop("notice_user", None)
            attrs.pop("notice_dept", None)
            attrs.pop("notice_role", None)
            if not attrs.get("notice_post"):
                raise ValidationError(_("The notice post cannot be null"))

        if notice_type == MessageContent.NoticeChoices.USER:
            attrs.pop("notice_role", None)
            attrs.pop("notice_dept", None)
            attrs.pop("notice_post", None)
            if not attrs.get("notice_user"):
                raise ValidationError(_("The notice user cannot be null"))

        files = attrs.get("files")
        if files is not None:
            del attrs["files"]
            # 媒体链接可能带短时效签名查询串：按 URL path 比对存储对象名
            file_names = []
            for file in files:
                raw_path = urlsplit(str(file)).path
                file_names.append(raw_path.split(os.path.join("/", settings.MEDIA_URL))[-1])
            queryset = UploadFile.objects.filter(filepath__in=file_names)
            attrs["file"] = get_filter_queryset(queryset, self.request.user).all()
        return attrs

    def update(self, instance: Any, validated_data: Any) -> Any:
        validated_data.pop("notice_type", None)  # 不能修改消息类型
        if instance.notice_type == MessageContent.NoticeChoices.SYSTEM:  # 系统通知不允许修改
            raise ValidationError(_("The system notice cannot be update"))
        return super().update(instance, validated_data)


class AnnouncementSerializer(NoticeMessageSerializer):
    def validate_notice_type(self, val: Any) -> Any:
        if MessageContent.NoticeChoices.NOTICE == val:
            return val
        raise ValidationError(_("Parameter error"))
