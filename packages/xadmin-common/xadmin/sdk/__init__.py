# -*- coding: utf-8 -*-
"""二开插件后端稳定 SDK（``xadmin.sdk``）。

本模块是 ``common.plugin_sdk`` 的稳定命名空间门面：

1. **对象恒等**：每个导出名都指向 ``common.plugin_sdk`` 的同一对象（再导出，不复制实现），
   打补丁 / 注入 / 类型判定不会因门面而错位；
2. **按需解析**：模块级只声明导出清单与 ``__getattr__``，首次访问时才解析提供方——
   避免仅 ``import xadmin.sdk`` 就提前加载 Django 模型与业务域符号；
3. **稳定面只增不删**：新增能力先进入 ``common.plugin_sdk``，本模块清单同步收录；
   废弃遵循 ``common.plugin_sdk`` 的稳定性契约（至少两个小版本过渡期）。

典型用法::

    from xadmin.sdk import BaseModelSet, BaseModelSerializer, DbAuditModel
    from xadmin.sdk import capability, get_capability, emit_event

类型检查由同目录上层的 ``py.typed`` 标记开启（PEP 561）。
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from common.plugin_sdk import CORE as CORE
    from common.plugin_sdk import MANIFEST_SCHEMA_VERSION as MANIFEST_SCHEMA_VERSION
    from common.plugin_sdk import OPTIONAL as OPTIONAL
    from common.plugin_sdk import PLUGIN_SDK_VERSION as PLUGIN_SDK_VERSION
    from common.plugin_sdk import STANDARD as STANDARD
    from common.plugin_sdk import ApprovalRequired as ApprovalRequired
    from common.plugin_sdk import BaseFilterSet as BaseFilterSet
    from common.plugin_sdk import BaseModelSerializer as BaseModelSerializer
    from common.plugin_sdk import BaseModelSet as BaseModelSet
    from common.plugin_sdk import CapabilityRecord as CapabilityRecord
    from common.plugin_sdk import ContractEntry as ContractEntry
    from common.plugin_sdk import ContractProvider as ContractProvider
    from common.plugin_sdk import ContractRequirement as ContractRequirement
    from common.plugin_sdk import ContractResolution as ContractResolution
    from common.plugin_sdk import DbAuditModel as DbAuditModel
    from common.plugin_sdk import DomainEvent as DomainEvent
    from common.plugin_sdk import DynamicPageNumber as DynamicPageNumber
    from common.plugin_sdk import EventHandlerRegistration as EventHandlerRegistration
    from common.plugin_sdk import ModuleSpec as ModuleSpec
    from common.plugin_sdk import PackageManifest as PackageManifest
    from common.plugin_sdk import SearchColumnsAction as SearchColumnsAction
    from common.plugin_sdk import SearchFieldsAction as SearchFieldsAction
    from common.plugin_sdk import capability as capability
    from common.plugin_sdk import emit_event as emit_event
    from common.plugin_sdk import get_biz_syncer as get_biz_syncer
    from common.plugin_sdk import get_capability as get_capability
    from common.plugin_sdk import get_capability_record as get_capability_record
    from common.plugin_sdk import get_logger as get_logger
    from common.plugin_sdk import list_capabilities as list_capabilities
    from common.plugin_sdk import list_event_handlers as list_event_handlers
    from common.plugin_sdk import load_package_manifest as load_package_manifest
    from common.plugin_sdk import publish_task as publish_task
    from common.plugin_sdk import register_as_period_task as register_as_period_task
    from common.plugin_sdk import register_capability as register_capability
    from common.plugin_sdk import register_contract as register_contract
    from common.plugin_sdk import register_event_handler as register_event_handler
    from common.plugin_sdk import require_human as require_human
    from common.plugin_sdk import reset_capabilities as reset_capabilities
    from common.plugin_sdk import reset_event_handlers as reset_event_handlers
    from common.plugin_sdk import resolve_contracts as resolve_contracts
    from common.plugin_sdk import shared_permissions as shared_permissions
    from common.plugin_sdk import unregister_capability as unregister_capability
    from common.plugin_sdk import unregister_contract as unregister_contract
    from common.plugin_sdk import unregister_event_handler as unregister_event_handler
    from common.plugin_sdk import validate_package_manifest as validate_package_manifest

__all__ = [
    "CORE",
    "MANIFEST_SCHEMA_VERSION",
    "OPTIONAL",
    "PLUGIN_SDK_VERSION",
    "STANDARD",
    "ApprovalRequired",
    "BaseFilterSet",
    "BaseModelSerializer",
    "BaseModelSet",
    "CapabilityRecord",
    "ContractEntry",
    "ContractProvider",
    "ContractRequirement",
    "ContractResolution",
    "DbAuditModel",
    "DomainEvent",
    "DynamicPageNumber",
    "EventHandlerRegistration",
    "ModuleSpec",
    "PackageManifest",
    "SearchColumnsAction",
    "SearchFieldsAction",
    "capability",
    "emit_event",
    "get_biz_syncer",
    "get_capability",
    "get_capability_record",
    "get_logger",
    "list_capabilities",
    "list_event_handlers",
    "load_package_manifest",
    "publish_task",
    "register_as_period_task",
    "register_capability",
    "register_contract",
    "register_event_handler",
    "require_human",
    "reset_capabilities",
    "reset_event_handlers",
    "resolve_contracts",
    "shared_permissions",
    "unregister_capability",
    "unregister_contract",
    "unregister_event_handler",
    "validate_package_manifest",
]

_SOURCE_MODULE = "common.plugin_sdk"


def __getattr__(name: str) -> Any:
    """按需从 ``common.plugin_sdk`` 解析稳定面符号并缓存为模块属性。"""
    if name not in __all__:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
            "（稳定 SDK 面未收录该名字；新能力先在内核 common.plugin_sdk 登记）"
        )
    from importlib import import_module

    value = getattr(import_module(_SOURCE_MODULE), name)
    globals()[name] = value
    return value
