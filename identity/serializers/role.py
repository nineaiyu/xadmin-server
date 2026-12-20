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
from identity.services.field_permissions import (
    current_field_grants,
    current_readonly_field_grants,
    normalize_field_grants,
    sync_role_field_permissions,
)
from system.contracts import FieldPermission

logger = get_logger(__name__)


class GrantDictField(serializers.DictField):
    """字段授权字典（导入口径）：空单元格归一为 {}（显式清空），非空按 JSON/字典校验。"""

    def to_file_internal_value(self, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return {}
        return value


class FieldPermissionSerializer(BaseModelSerializer):
    class Meta:
        model = FieldPermission
        fields = ["pk", "role", "menu", "field", "readonly_field"]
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
            "rules",
            "updated_time",
            "field",
            "fields",
            "field_readonly",
            "readonly_fields",
        ]
        table_fields = [
            "pk",
            "name",
            "code",
            "is_active",
            "builtin",
            "user_count",
            "description",
            "rules",
            "updated_time",
        ]
        read_only_fields = ["pk", "builtin"]
        extra_kwargs = {
            "menu": {"attrs": ["pk", "name"], "many": True, "input_type": "input"},
            "rules": {
                "required": False,
                "attrs": ["pk", "name", "get_mode_type_display"],
                "format": "{name}",
                "many": True,
            },
        }

    # 上面写的 extra_kwargs['menu'] 和下面下结果一样，但是上面写法少写了 label 和 queryset
    # menu = BasePrimaryKeyRelatedField(queryset=Menu.objects, many=True, label=_("Menu"), attrs=['pk', 'name'],
    #                                   input_type="input")

    # field和fields 设置两个相同的label，可以进行文件导入导出
    field = serializers.SerializerMethodField(read_only=True, label=_("Fields"))
    fields = GrantDictField(write_only=True, required=False, label=_("Fields"))
    field_readonly = serializers.SerializerMethodField(read_only=True, label=_("Read-only fields"))
    readonly_fields = GrantDictField(write_only=True, required=False, label=_("Read-only fields"))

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

        仅对「提交中最深的选中节点」做向下展开：前端授权树会把选中节点的祖先目录
        一并放进 menu 列表（用于展示完整父链），若这些祖先也被当作整页/整目录勾选
        展开，勾选单个权限点会静默放大成整个父目录的授权（菜单越权）。祖先目录已在
        选中集中且有后代被选中，故不参与展开；无选中后代的页面/目录仍是折叠态，
        按整棵子树展开。
        """
        from system.models import Menu

        selected = {menu.pk: menu for menu in (value or [])}
        rows = list(Menu.objects.filter(deleted_at__isnull=True).values_list("id", "parent_id", "is_active"))
        parent_by_id = {pk: parent_id for pk, parent_id, _ in rows}
        # 选中节点中「已有后代同时被选中」的是父链上下文节点，不得向下展开
        ancestors_of_selected: set[Any] = set()
        for pk in selected:
            parent_id = parent_by_id.get(pk)
            seen_parents: set[Any] = set()
            while parent_id and parent_id not in seen_parents:
                seen_parents.add(parent_id)
                if parent_id in selected:
                    ancestors_of_selected.add(parent_id)
                parent_id = parent_by_id.get(parent_id)
        frontier = [pk for pk in selected if pk not in ancestors_of_selected]
        while frontier:
            children = list(Menu.objects.filter(parent_id__in=frontier))
            frontier = []
            for child in children:
                if child.pk in selected:
                    continue
                selected[child.pk] = child
                frontier.append(child.pk)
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

    @staticmethod
    def _field_permission_rows(obj: Any) -> Any:
        """字段授权行：优先复用导出/详情预取缓存，未预取时按原口径查询。"""
        cache = getattr(obj, "_prefetched_objects_cache", None) or {}
        prefetched = cache.get("fieldpermission_set")
        if prefetched is not None:
            return prefetched
        return FieldPermission.objects.filter(role=obj).prefetch_related("field", "readonly_field")

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_field(self, obj: Any) -> Any:
        # 前端授权树回显契约（treeKeys.ts）：{menuPk: [fieldPk]}，pk 一律为纯字符串。
        # 不能经 FieldPermissionSerializer 取值：BasePrimaryKeyRelatedField 默认输出
        # {'pk':..., 'label':...} 结构，会把字典键变成 str(dict)、值变成 dict 列表，
        # 前端合成键匹配不到树节点，勾选回显全丢（表现为字段权限设置后不渲染）。
        data = {}
        for fp in self._field_permission_rows(obj):
            data[str(fp.menu_id)] = [str(item.pk) for item in fp.field.all()]
        return data

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_field_readonly(self, obj: Any) -> Any:
        """只读字段回显：``{menuPk: [fieldPk]}``，仅输出非空项（只读与可见白名单取交集）。"""
        data = {}
        for fp in self._field_permission_rows(obj):
            visible = [str(item.pk) for item in fp.field.all()]
            readonly_pks = {str(item.pk) for item in fp.readonly_field.all()}
            selected = [pk for pk in visible if pk in readonly_pks]
            if selected:
                data[str(fp.menu_id)] = selected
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
    def _validate_field_refs(cls, fields: Any, readonly_fields: Any = None) -> None:
        """整份提交引用的权限点 / 字段必须存在（fields 与 readonly_fields 同口径校验）。"""
        from system.contracts import Menu, ModelLabelField

        menu_ids = {str(menu) for menu in (fields or {})}
        field_ids = {str(pk) for field_pks in (fields or {}).values() for pk in field_pks or []}
        for menu, field_pks in (readonly_fields or {}).items():
            menu_ids.add(str(menu))
            field_ids.update(str(pk) for pk in field_pks or [])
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

    @staticmethod
    def _readonly_target(readonly_fields: Any, fields: Any) -> dict[str, list[str]]:
        """只读集合归一并与可见白名单取交集（只读仅在可见字段内生效）。"""
        visible = {menu: set(field_pks) for menu, field_pks in normalize_field_grants(fields).items()}
        target: dict[str, list[str]] = {}
        for menu, field_pks in normalize_field_grants(readonly_fields).items():
            effective = [pk for pk in field_pks if pk in visible.get(menu, set())]
            if effective:
                target[menu] = effective
        return target

    def _sync_grants(
        self,
        instance: Any,
        fields: Any,
        *,
        fields_submitted: bool,
        readonly_fields: Any,
        readonly_submitted: bool,
    ) -> None:
        """字段授权与只读字段授权的整份差量落库：先校验引用，结束后只失效一次。"""
        if not fields_submitted and not readonly_submitted:
            return
        if not fields_submitted:
            fields = current_field_grants(instance)
        effective_fields = normalize_field_grants(fields)
        self._validate_field_refs(
            fields if fields_submitted else None,
            readonly_fields if readonly_submitted else None,
        )
        if readonly_submitted:
            readonly_target = self._readonly_target(readonly_fields, effective_fields)
        else:
            readonly_target = self._readonly_target(current_readonly_field_grants(instance), effective_fields)
        sync_role_field_permissions(instance, effective_fields, readonly_fields=readonly_target)

    def _sync_fields(self, fields: Any, instance: Any) -> None:
        """整份字段授权差量落库：只写变化部分，结束后统一失效一次。"""
        self._validate_field_refs(fields)
        sync_role_field_permissions(instance, fields)

    def update(self, instance: Any, validated_data: Any) -> Any:
        # 空字典是显式「清空字段授权」，与「未提交 fields 键」语义不同：
        # 未提交键保留原授权，提交 {} 删除全部 FieldPermission（前端撤销白名单的唯一通道）
        missing = object()
        fields = validated_data.pop("fields", missing)
        readonly_fields = validated_data.pop("readonly_fields", missing)
        with transaction.atomic():
            instance = super().update(instance, validated_data)
            self._sync_grants(
                instance,
                fields if fields is not missing else None,
                fields_submitted=fields is not missing,
                readonly_fields=readonly_fields if readonly_fields is not missing else None,
                readonly_submitted=readonly_fields is not missing,
            )
        return instance

    def create(self, validated_data: Any) -> Any:
        fields = validated_data.pop("fields", {})
        readonly_fields = validated_data.pop("readonly_fields", None)
        with transaction.atomic():
            instance = super().create(validated_data)
            self._sync_grants(
                instance,
                fields,
                fields_submitted=True,
                readonly_fields=readonly_fields or {},
                readonly_submitted=True,
            )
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
            "rules",
            "builtin",
            "description",
            "updated_time",
            "deleted_at",
            "field",
            "fields",
            "field_readonly",
            "readonly_fields",
        ]
        # 主列表列白名单：deleted_at（回收站口径）/ field / fields 不上主表格
        table_fields = [
            "pk",
            "name",
            "is_active",
            "code",
            "user_count",
            "menu",
            "rules",
            "builtin",
            "description",
            "updated_time",
        ]
        read_only_fields = [x.name for x in UserRole._meta.fields]
        extra_kwargs = {
            "rules": {
                "required": False,
                "attrs": ["pk", "name", "get_mode_type_display"],
                "format": "{name}",
                "many": True,
            },
        }

    # 列表行的 field 刻意只是空列表占位（不逐行回显字段权限字典：整页逐行查
    # FieldPermission 的查询与体积成本都不可接受），编辑回显以 retrieve 的
    # get_field 逐对象输出为准
    field = serializers.ListField(default=[], read_only=True)
    field_readonly = serializers.ListField(default=[], read_only=True)
    menu = serializers.SerializerMethodField(read_only=True)

    @extend_schema_field(serializers.ListField)
    def get_menu(self, instance: Any) -> Any:
        return []
