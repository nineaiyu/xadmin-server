#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : config
# author : ly_13
# date : 6/16/2023
from typing import Any

from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from drf_spectacular.plumbing import build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import ValidationError

from common.core.filter import BaseFilterSet, PkMultipleFilter
from common.core.modelset import BaseModelSet, ImportExportDataAction
from common.core.package import SettingsSchemaError, SettingValueError, find_package_settings_schema
from common.core.permission_meta import parent_fallback_action, shared_list_action
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from system.models import SystemConfig, UserPersonalConfig
from system.serializers.config import (
    SystemConfigSerializer,
    UserPersonalConfigExportImportSerializer,
    UserPersonalConfigSerializer,
    registered_config_key_types,
)
from system.services.config import list_package_settings_views, save_package_setting
from system.services.modelset import InvalidConfigCacheAction

logger = get_logger(__name__)


def _validation_error_text(exc: ValidationError) -> str:
    """把 DRF ValidationError 的嵌套 detail 压成一行可读文案（不外泄内部结构）。"""
    detail = exc.detail
    if isinstance(detail, dict):
        parts: list[str] = []
        for field, errors in detail.items():
            items = errors if isinstance(errors, (list, tuple)) else [errors]
            text = "；".join(str(item) for item in items)
            parts.append(text if field == "non_field_errors" else f"{field}: {text}")
        return "；".join(parts)
    if isinstance(detail, (list, tuple)):
        return "；".join(str(item) for item in detail)
    return str(detail)


class SystemConfigFilter(BaseFilterSet):
    # UserPersonalConfig 主键是 BigAuto：UUIDFilter 会让 pk 搜索恒为空/400
    pk = filters.NumberFilter(field_name="id")
    key = filters.CharFilter(field_name="key", lookup_expr="icontains")
    value = filters.CharFilter(field_name="value", lookup_expr="icontains")

    class Meta:
        model = SystemConfig
        fields = ["pk", "is_active", "key", "inherit", "access", "value", "description"]


class SystemConfigViewSet(BaseModelSet, InvalidConfigCacheAction, ImportExportDataAction):
    """系统配置"""

    queryset = SystemConfig.objects.all()
    serializer_class = SystemConfigSerializer
    ordering_fields = ["created_time"]
    filterset_class = SystemConfigFilter

    @extend_schema(request=None, responses=get_default_response_schema())
    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除{cls}并清理缓存"""
        # 一次取实例复用：先清缓存再删除（父类 destroy 会再次 get_object，这里等价展开）
        instance = self.get_object()
        self._invalidate_config_cache(instance)
        self.perform_destroy(instance)
        return ApiResponse()

    @shared_list_action(methods=["get"], detail=False, url_path="registered-keys")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def registered_keys(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """注册配置键清单

        键名 + 期望值类型名：配置页键枚举提示的数据源
        """
        return ApiResponse(data={"keys": [{"key": k, "type": t} for k, t in registered_config_key_types().items()]})

    @extend_schema(responses=get_default_response_schema())
    @shared_list_action(methods=["get"], detail=False, url_path="package-schemas")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根
    def package_schemas(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件配置 Schema 清单

        列出声明了配置 Schema 的包与条目元数据（类型 / 默认值 / 枚举 / 是否密钥 /
        是否需重启）及当前生效值；密钥条目出口掩码，绝不下发明文。
        """
        return ApiResponse(data={"packages": list_package_settings_views()})

    @extend_schema(
        request=build_object_type(
            properties={
                "package_id": build_basic_type(OpenApiTypes.STR),
                "key": build_basic_type(OpenApiTypes.STR),
                "value": build_basic_type(OpenApiTypes.ANY),
            },
            required=["package_id", "key"],
            description="按包配置 Schema 保存单个配置项（value 类型随条目 Schema）",
        ),
        responses=get_default_response_schema(),
    )
    @parent_fallback_action(methods=["post"], detail=False, url_path="package-settings")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根
    def package_settings(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """保存插件配置项

        请求体 ``{package_id, key, value}``：按包配置 Schema 校验并写入配置键，
        成功返回掩码后的值；未知包 / 未知键 / 类型或枚举校验失败返回 code=1001。
        """
        payload = request.data
        if not isinstance(payload, dict):
            return ApiResponse(code=1001, detail=_("Config payload must be a JSON object"))
        package_id = payload.get("package_id")
        key = payload.get("key")
        if (
            not isinstance(package_id, str)
            or not package_id.strip()
            or not isinstance(key, str)
            or not key.strip()
            or "value" not in payload
        ):
            return ApiResponse(code=1001, detail=_("package_id, key and value are required"))
        try:
            schema = find_package_settings_schema(package_id.strip())
        except SettingsSchemaError as exc:
            return ApiResponse(code=1001, detail=str(exc))
        if schema is None:
            return ApiResponse(code=1001, detail=_("Unknown package settings schema: {}").format(package_id))
        entry = schema.get(key.strip())
        if entry is None:
            return ApiResponse(code=1001, detail=_("Unknown config key: {}").format(key))
        try:
            value = save_package_setting(
                schema,
                entry.key,
                payload.get("value"),
                user=request.user,
                request=request,
                mask_secret=True,
            )
        except SettingValueError as exc:
            return ApiResponse(code=1001, detail=str(exc))
        except ValidationError as exc:
            return ApiResponse(code=1001, detail=_validation_error_text(exc))
        return ApiResponse(data={"key": entry.key, "value": value, "restart_required": entry.requires_restart})


class UserPersonalConfigFilter(SystemConfigFilter):
    # UserPersonalConfig 主键是 BigAuto：UUIDFilter 会让 pk 搜索恒为空/400
    pk = filters.NumberFilter(field_name="id")
    username = filters.CharFilter(field_name="owner__username", lookup_expr="icontains")
    owner_id = PkMultipleFilter(input_type="api-search-user")

    class Meta:
        model = UserPersonalConfig
        fields = ["pk", "is_active", "key", "access", "username", "owner_id", "value", "description"]


class UserPersonalConfigViewSet(SystemConfigViewSet):
    """用户配置"""

    queryset = UserPersonalConfig.objects.all()
    serializer_class = UserPersonalConfigSerializer
    ordering_fields = ["created_time"]
    filterset_class = UserPersonalConfigFilter
    import_data_serializer_class = UserPersonalConfigExportImportSerializer
    export_data_serializer_class = UserPersonalConfigExportImportSerializer

    @shared_list_action(methods=["get"], detail=False, url_path="registered-keys")  # type: ignore[untyped-decorator]  # 第三方装饰器无类型存根
    def registered_keys(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """注册键清单（仅系统配置）

        用户配置继承该动作会形成语义错误的空转端点。
        """
        return ApiResponse(code=1001, detail=_("Not supported for user config"))

    @shared_list_action(methods=["get"], detail=False, url_path="package-schemas")  # type: ignore[untyped-decorator]  # 第三方装饰器无类型存根
    def package_schemas(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件配置 Schema（仅系统配置）"""
        return ApiResponse(code=1001, detail=_("Not supported for user config"))

    @parent_fallback_action(methods=["post"], detail=False, url_path="package-settings")  # type: ignore[untyped-decorator]  # 第三方装饰器无类型存根
    def package_settings(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """保存插件配置（仅系统配置）"""
        return ApiResponse(code=1001, detail=_("Not supported for user config"))
