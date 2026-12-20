#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : role
# author : ly_13
# date : 8/10/2024
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.relations import PrimaryKeyRelatedField

from common.core.response.validation import ActiveUniqueValidationMixin
from common.core.serializers import BaseModelSerializer
from common.utils import get_logger
from identity.models import UserRole
from identity.services.field_permissions import sync_role_field_permissions
from system.contracts import FieldPermission

logger = get_logger(__name__)


class FieldPermissionSerializer(BaseModelSerializer):
    class Meta:
        model = FieldPermission
        fields = ["pk", "role", "menu", "field"]
        read_only_fields = ["pk"]


class RoleSerializer(ActiveUniqueValidationMixin, BaseModelSerializer):
    class Meta:
        model = UserRole
        fields = [
            "pk",
            "name",
            "code",
            "is_active",
            "builtin",
            "user_count",
            "description",
            "menu",
            "updated_time",
            "field",
            "fields",
        ]
        table_fields = ["pk", "name", "code", "is_active", "builtin", "user_count", "description", "updated_time"]
        read_only_fields = ["pk", "builtin"]
        extra_kwargs = {"menu": {"attrs": ["pk", "name"], "many": True, "input_type": "input"}}

    # 上面写的 extra_kwargs['menu'] 和下面下结果一样，但是上面写法少写了 label 和 queryset
    # menu = BasePrimaryKeyRelatedField(queryset=Menu.objects, many=True, label=_("Menu"), attrs=['pk', 'name'],
    #                                   input_type="input")

    # field和fields 设置两个相同的label，可以进行文件导入导出
    field = serializers.SerializerMethodField(read_only=True, label=_("Fields"))
    fields = serializers.DictField(write_only=True, required=False, label=_("Fields"))

    # 关联计数声明：列表/详情/导出由 RelationCountMixin 预聚合（与影响面同源，
    # 角色→用户为「删除/停用影响谁」的同一口径）；单对象序列化回退为单次 COUNT
    relation_count_fields = {"user_count": Count("userinfo", filter=Q(userinfo__deleted_at__isnull=True))}
    user_count = serializers.SerializerMethodField(read_only=True, label=_("User count"))

    @extend_schema_field(serializers.IntegerField)
    def get_user_count(self, obj: Any) -> Any:
        count = getattr(obj, "user_count", None)
        return count if count is not None else obj.userinfo_set.count()

    def validate_menu(self, value: Any) -> Any:
        """页面/目录勾选展开为「自身 + 全部后代权限点 + 全部祖先目录」。

        授权树把「整页已授权」折叠成页面键提交（回显/提交同形）；运行时权限只认
        menu_type=PERMISSION 的记录，若不向下展开，编辑任意节点后保存会静默删除该页
        所有接口权限（菜单仍可见、接口 403）。向上补齐**活跃**祖先目录：只勾叶子
        页面/权限点时父链缺失，该页会在导航树里失去归属（被当成顶级菜单挂到默认
        分组下）；停用目录不进路由，授权它既不可见也会污染「持有全部活跃菜单」口径。
        """
        from system.models import Menu

        selected = {menu.pk: menu for menu in (value or [])}
        frontier = list(selected)
        while frontier:
            children = list(Menu.objects.filter(parent_id__in=frontier))
            frontier = []
            for child in children:
                if child.pk in selected:
                    continue
                selected[child.pk] = child
                frontier.append(child.pk)
        rows = list(Menu.objects.filter(deleted_at__isnull=True).values_list("id", "parent_id", "is_active"))
        parent_by_id = {pk: parent_id for pk, parent_id, _ in rows}
        active_ids = {pk for pk, _, is_active in rows if is_active}
        missing: set[Any] = set()
        for pk in list(selected):
            parent_id = parent_by_id.get(pk)
            seen: set[Any] = set()
            while parent_id and parent_id not in selected and parent_id not in missing and parent_id not in seen:
                seen.add(parent_id)
                if parent_id in active_ids:
                    missing.add(parent_id)
                parent_id = parent_by_id.get(parent_id)
        if missing:
            for menu in Menu.objects.filter(pk__in=missing):
                selected[menu.pk] = menu
        return list(selected.values())

    def validate_name(self, value: Any) -> Any:
        # 唯一性为「未删除数据」条件约束（见 Meta.constraints），走共享 mixin 显式校验
        return self._validate_active_unique("name", value)

    def validate_code(self, value: Any) -> Any:
        return self._validate_active_unique("code", value)

    def validate(self, attrs: Any) -> Any:
        # 内置角色不可改 code（code 被代码与治理配置引用）；create 占用内置 code
        # 已由 validate_code 拦截，这里拦 update 改名场景
        if self.instance is not None and self.instance.builtin:
            new_code = attrs.get("code", self.instance.code)
            if new_code != self.instance.code:
                raise serializers.ValidationError({"code": _("Builtin role code cannot be changed")})
        return attrs

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_field(self, obj: Any) -> Any:
        # 前端授权树回显契约（treeKeys.ts）：{menuPk: [fieldPk]}，pk 一律为纯字符串。
        # 不能经 FieldPermissionSerializer 取值：BasePrimaryKeyRelatedField 默认输出
        # {'pk':..., 'label':...} 结构，会把字典键变成 str(dict)、值变成 dict 列表，
        # 前端合成键匹配不到树节点，勾选回显全丢（表现为字段权限设置后不渲染）。
        data = {}
        for fp in FieldPermission.objects.filter(role=obj).prefetch_related("field"):
            data[str(fp.menu_id)] = [str(item.pk) for item in fp.field.all()]
        return data

    def save_fields(self, fields: Any, instance: Any) -> None:
        """逐权限点经序列化器建行（单点写入口径；整份提交走差量同步 ``_sync_fields``）。"""
        for k, v in fields.items():
            serializer = FieldPermissionSerializer(
                data={"role": instance.pk, "menu": k, "field": v}, ignore_field_permission=True
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

    @staticmethod
    def _missing_refs(model: Any, pks: set[str]) -> set[str]:
        """pks 中不存在的引用；格式非法（如非 UUID）按不存在处理，与 DRF 主键字段同口径。"""
        parsed: dict[str, Any] = {}
        for pk in pks:
            try:
                parsed[pk] = model._meta.pk.to_python(pk)
            except (DjangoValidationError, ValueError, TypeError):
                continue
        existing = {str(pk) for pk in model.objects.filter(pk__in=list(parsed.values())).values_list("pk", flat=True)}
        return (pks - set(parsed)) | {pk for pk, value in parsed.items() if str(value) not in existing}

    @classmethod
    def _validate_field_refs(cls, fields: Any) -> None:
        """整份提交引用的权限点 / 字段必须存在（与逐行序列化器校验同一错误口径）。"""
        from system.contracts import Menu, ModelLabelField

        menu_ids = {str(menu) for menu in fields}
        field_ids = {str(pk) for field_pks in fields.values() for pk in field_pks or []}
        errors: dict[str, list[str]] = {}
        # 复用 DRF 主键字段的错误文案（延迟翻译：随请求语言走 rest_framework 自带的词条）
        template = PrimaryKeyRelatedField.default_error_messages["does_not_exist"]
        for key, missing in (
            ("menu", cls._missing_refs(Menu, menu_ids)),
            ("field", cls._missing_refs(ModelLabelField, field_ids)),
        ):
            if missing:
                errors[key] = [str(template).format(pk_value=pk) for pk in sorted(missing)]
        if errors:
            raise serializers.ValidationError(errors)

    def _sync_fields(self, fields: Any, instance: Any) -> None:
        """整份字段授权差量落库：只写变化部分，结束后统一失效一次。"""
        self._validate_field_refs(fields)
        sync_role_field_permissions(instance, fields)

    def update(self, instance: Any, validated_data: Any) -> Any:
        # 空字典是显式「清空字段授权」，与「未提交 fields 键」语义不同：
        # 未提交键保留原授权，提交 {} 删除全部 FieldPermission（前端撤销白名单的唯一通道）
        missing = object()
        fields = validated_data.pop("fields", missing)
        with transaction.atomic():
            instance = super().update(instance, validated_data)
            if fields is not missing:
                self._sync_fields(fields, instance)
        return instance

    def create(self, validated_data: Any) -> Any:
        fields = validated_data.pop("fields", {})
        with transaction.atomic():
            instance = super().create(validated_data)
            self._sync_fields(fields, instance)
        return instance


class ListRoleSerializer(RoleSerializer):
    class Meta:
        model = UserRole
        fields = [
            "pk",
            "name",
            "is_active",
            "code",
            "user_count",
            "menu",
            "builtin",
            "description",
            "updated_time",
            "deleted_at",
            "field",
            "fields",
        ]
        # 主列表列白名单：deleted_at（回收站口径）/ field / fields 不上主表格
        table_fields = [
            "pk",
            "name",
            "is_active",
            "code",
            "user_count",
            "menu",
            "builtin",
            "description",
            "updated_time",
        ]
        read_only_fields = [x.name for x in UserRole._meta.fields]

    # 列表行的 field 刻意只是空列表占位（不逐行回显字段权限字典：整页逐行查
    # FieldPermission 的查询与体积成本都不可接受），编辑回显以 retrieve 的
    # get_field 逐对象输出为准
    field = serializers.ListField(default=[], read_only=True)
    menu = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field(serializers.ListField)
    def get_menu(self, instance: Any) -> Any:
        return []
