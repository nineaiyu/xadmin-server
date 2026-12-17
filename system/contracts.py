#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""system 域对外契约出口（跨 app 只允许从这里导入）。

当前提供 typed 设置页所需的 SystemConfig 模型与写入服务，以及 platform 域
（菜单 / 权限 / 字典 / 标签 / 模型字段 / 权限同步与模型集混入）的懒加载再导出。
本模块只做同源转发，不复制实现；存在跨 app 循环引用风险的符号经 PEP 562
``__getattr__`` 按需解析（对象与源模块 ``is`` 恒等）。
"""

from typing import TYPE_CHECKING, Any

from system.models import SystemConfig
from system.services.config import (
    read_package_setting,
    save_package_setting,
    save_system_config_value,
)

__all__ = [
    "AnnotateUserCountMixin",  # noqa: F822
    "ChangeRolePermissionAction",  # noqa: F822
    "DataPermission",  # noqa: F822
    "DeptPreviewAction",  # noqa: F822
    "FieldPermission",  # noqa: F822
    "Menu",  # noqa: F822
    "ModeTypeAbstract",  # noqa: F822
    "ModelLabelField",  # noqa: F822
    "PRE_SPLIT_TABLES",  # noqa: F822
    "PermissionPreviewAction",  # noqa: F822
    "PostPreviewAction",  # noqa: F822
    "RolePreviewAction",  # noqa: F822
    "SystemConfig",
    "TagChoiceFilter",  # noqa: F822
    "TagFilterBackend",  # noqa: F822
    "TagFilterMixin",  # noqa: F822
    "TaggedObjectSerializerMixin",  # noqa: F822
    "TaggedPrefetchMixin",  # noqa: F822
    "alert_counts",  # noqa: F822
    "build_route_index",  # noqa: F822
    "collect_error_events",  # noqa: F822
    "collect_task_events",  # noqa: F822
    "fill_field_permissions",  # noqa: F822
    "get_dict_items",  # noqa: F822
    "issue_system_config_secret",  # noqa: F822
    "list_dict_types",  # noqa: F822
    "model_field_known",  # noqa: F822
    "module_impact",  # noqa: F822
    "read_model_rows",  # noqa: F822
    "read_package_setting",
    "save_package_setting",
    "save_system_config_value",
]

# 惰性再导出表：契约名 -> 提供方模块
_LAZY_EXPORTS = {
    "AnnotateUserCountMixin": "system.services.modelset",
    "ChangeRolePermissionAction": "system.services.modelset",
    "DeptPreviewAction": "system.services.modelset",
    "PermissionPreviewAction": "system.services.modelset",
    "PostPreviewAction": "system.services.modelset",
    "RolePreviewAction": "system.services.modelset",
    "DataPermission": "system.models",
    "FieldPermission": "system.models",
    "Menu": "system.models",
    "ModeTypeAbstract": "system.models",
    "ModelLabelField": "system.models",
    "TaggedObjectSerializerMixin": "system.serializers.tag",
    "TagChoiceFilter": "system.services.tag_filters",
    "TagFilterBackend": "system.services.tag_filters",
    "TagFilterMixin": "system.services.tag_filters",
    "TaggedPrefetchMixin": "system.services.tag_filters",
    "alert_counts": "system.services.monitor.events",
    "collect_error_events": "system.services.monitor.events",
    "collect_task_events": "system.services.monitor.events",
    "build_route_index": "system.services.permission_sync",
    "fill_field_permissions": "system.services.permission_sync",
    "get_dict_items": "system.services",
    "issue_system_config_secret": "system.services.credential_rotate",
    "list_dict_types": "system.services",
    "model_field_known": "system.services.modelfield",
    "module_impact": "system.services.module_impact",
    "read_model_rows": "system.services.seeding",
    "PRE_SPLIT_TABLES": "system.services.migration_ledger",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from system.models import DataPermission as DataPermission  # noqa: F401
    from system.models import FieldPermission as FieldPermission  # noqa: F401
    from system.models import Menu as Menu  # noqa: F401
    from system.models import ModelLabelField as ModelLabelField  # noqa: F401
    from system.models import ModeTypeAbstract as ModeTypeAbstract  # noqa: F401
    from system.serializers.tag import TaggedObjectSerializerMixin as TaggedObjectSerializerMixin  # noqa: F401
    from system.services import get_dict_items as get_dict_items  # noqa: F401
    from system.services import list_dict_types as list_dict_types  # noqa: F401
    from system.services.credential_rotate import issue_system_config_secret as issue_system_config_secret  # noqa: F401
    from system.services.migration_ledger import PRE_SPLIT_TABLES as PRE_SPLIT_TABLES  # noqa: F401
    from system.services.modelfield import model_field_known as model_field_known  # noqa: F401
    from system.services.modelset import AnnotateUserCountMixin as AnnotateUserCountMixin  # noqa: F401
    from system.services.modelset import ChangeRolePermissionAction as ChangeRolePermissionAction  # noqa: F401
    from system.services.modelset import DeptPreviewAction as DeptPreviewAction  # noqa: F401
    from system.services.modelset import PermissionPreviewAction as PermissionPreviewAction  # noqa: F401
    from system.services.modelset import PostPreviewAction as PostPreviewAction  # noqa: F401
    from system.services.modelset import RolePreviewAction as RolePreviewAction  # noqa: F401
    from system.services.module_impact import module_impact as module_impact  # noqa: F401
    from system.services.monitor.events import alert_counts as alert_counts  # noqa: F401
    from system.services.monitor.events import collect_error_events as collect_error_events  # noqa: F401
    from system.services.monitor.events import collect_task_events as collect_task_events  # noqa: F401
    from system.services.permission_sync import build_route_index as build_route_index  # noqa: F401
    from system.services.permission_sync import fill_field_permissions as fill_field_permissions  # noqa: F401
    from system.services.seeding import read_model_rows as read_model_rows  # noqa: F401
    from system.services.tag_filters import TagChoiceFilter as TagChoiceFilter  # noqa: F401
    from system.services.tag_filters import TagFilterBackend as TagFilterBackend  # noqa: F401
    from system.services.tag_filters import TagFilterMixin as TagFilterMixin  # noqa: F401
    from system.services.tag_filters import TaggedPrefetchMixin as TaggedPrefetchMixin  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
