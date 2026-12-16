#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大屏模板 / 模板历史版本 / 大屏布局版本 / 云端剪贴板 / 远程控制指令序列化器。

自 ``screen.py`` 拆分（文件行数门禁），行为不变：类名、字段、校验文案与导入面
全部保持原样，旧路径 ``dataset.serializers.screen`` 经门面再导出。

模板与剪贴板载荷与自由画布同形，复用同一份归一化与引用可见性校验
（``dataset.serializers.screen_detail`` 的 ``layout_references`` /
``check_metric_value_fields``）；差异只在「空载荷是否允许」：模板拒绝空载荷，
剪贴板允许（= 已清空）。
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from common.core.serializers import BaseModelSerializer
from dataset.models.dataset import ScreenClipboard, ScreenTemplate, ScreenTemplateVersion, ScreenVersion
from dataset.serializers.screen_detail import check_metric_value_fields, layout_references, request_user
from dataset.utils.screen_layout import (
    SCREEN_MAX_GROUP,
    ScreenLayoutError,
    normalize_screen_clipboard,
    normalize_screen_template,
)


class ScreenTemplateSerializer(BaseModelSerializer):
    """大屏模板（团队共享）：载荷与自由画布同形，复用同一份归一化与校验。

    引用可见性口径与保存大屏一致（引用不可见即拒绝）——模板是「将来要落到大屏上的
    布局」，放行不可见引用只会把 400 推迟到应用模板那一刻。
    """

    ignore_field_permission = True
    # 非创建者修改/删除被写守卫拒绝（1003）：下发 is_owner 供行内按钮显隐
    row_owner_guard = True
    base_version = serializers.IntegerField(write_only=True, required=False, min_value=0)

    class Meta:
        model = ScreenTemplate
        fields = [
            "pk",
            "base_version",
            "name",
            "group",
            "free_layout",
            "visibility",
            "created_time",
            "updated_time",
        ]
        read_only_fields = ["pk", "created_time", "updated_time"]
        # RePlusPage 列表列
        table_fields = ["name", "group", "visibility", "updated_time"]

    def validate(self, attrs: Any) -> Any:
        """模板乐观锁：客户端携带 base_version 时与当前最新版本比对。"""
        base_version = attrs.pop("base_version", None)
        if base_version is not None and self.instance is not None:
            latest = self.instance.versions.first()
            current = latest.version if latest else 0
            if int(base_version) != int(current):
                raise serializers.ValidationError(
                    {"base_version": _("The content has been modified by another user; reload before saving")}
                )
        return attrs

    def validate_group(self, value: Any) -> str:
        """分组名：去空白 + 长度上限（空 = 未分组）。"""
        group = str(value or "").strip()
        if len(group) > SCREEN_MAX_GROUP:
            raise serializers.ValidationError(_("Group name is too long"))
        return group

    def validate_free_layout(self, value: Any) -> Any:
        """模板载荷：像素坐标 + 基准设计画幅（与自由画布同一套白名单与常量）。

        空模板（无窗格）拒绝——模板的语义就是「可复用的窗格骨架」。
        """
        panes = value.get("panes") if isinstance(value, dict) else None
        known_dashboards, known_datasets, datasets = layout_references(request_user(self), panes)
        try:
            free_layout = normalize_screen_template(value, known_dashboards, known_datasets)
        except ScreenLayoutError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        check_metric_value_fields(free_layout.get("panes") or [], datasets)
        return free_layout


class ScreenTemplateVersionSerializer(BaseModelSerializer):
    """模板历史版本（只读列表形态）：回滚目标选择用，不做写操作。"""

    ignore_field_permission = True

    class Meta:
        model = ScreenTemplateVersion
        fields = ["pk", "version", "name", "group", "free_layout", "created_time"]
        read_only_fields = fields


class ScreenVersionSerializer(BaseModelSerializer):
    """大屏布局历史版本（只读列表形态）：回滚目标选择用，不做写操作。"""

    ignore_field_permission = True

    class Meta:
        model = ScreenVersion
        fields = ["pk", "version", "layout", "layout_mode", "free_layout", "created_time"]
        read_only_fields = fields


class ScreenClipboardSerializer(BaseModelSerializer):
    """云端剪贴板（按用户单槽）：载荷与自由画布同形，允许为空（= 已清空）。"""

    ignore_field_permission = True

    class Meta:
        model = ScreenClipboard
        fields = ["pk", "free_layout", "updated_time"]
        read_only_fields = ["pk", "updated_time"]

    def validate_free_layout(self, value: Any) -> Any:
        """剪贴板载荷：与模板/自由画布同一份白名单；**允许空**（清空剪贴板）。"""
        panes = value.get("panes") if isinstance(value, dict) else None
        known_dashboards, known_datasets, datasets = layout_references(request_user(self), panes)
        try:
            return normalize_screen_clipboard(value, known_dashboards, known_datasets)
        except ScreenLayoutError as exc:
            raise serializers.ValidationError(str(exc)) from exc


class ScreenCommandSerializer(serializers.Serializer):
    """大屏远程控制指令：switch 需 dashboard_pk、page 需 index、refresh/auto 无参。"""

    command = serializers.ChoiceField(
        choices=[
            ("switch", _("Switch dashboard")),
            ("page", _("Go to page")),
            ("refresh", _("Refresh data")),
            ("auto", _("Resume carousel")),
        ],
        label=_("Command"),
    )
    dashboard_pk = serializers.CharField(required=False, allow_blank=True, default="", label=_("Dashboard"))
    index = serializers.IntegerField(required=False, min_value=0, label=_("Page index"))

    def validate(self, attrs: Any) -> Any:
        if attrs["command"] == "switch" and not attrs.get("dashboard_pk"):
            raise serializers.ValidationError(_("dashboard_pk is required for switch"))
        if attrs["command"] == "page" and attrs.get("index") is None:
            raise serializers.ValidationError(_("index is required for page"))
        return attrs
