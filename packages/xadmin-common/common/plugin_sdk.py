#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""二开插件稳定导入面（框架 SDK 门面）。

插件（``examples/plugins/`` 与外部二开包）的**全部**后端能力都从这里取，
不要直接依赖内核内部实现路径。实现模块会随重构按域拆分（例如
``common/core/modelset/metadata.py`` 是从 ``modelset.py`` 拆出来的），
而本模块给出的名字不会移动。

稳定性契约：

1. **稳定面，新增不删**：新能力以「新增导出名」的方式进入本模块；
   确需废弃时先在文档与本模块 docstring 标注废弃原因，保留**至少两个小版本**
   的过渡期（期间行为与对象身份不变），之后才移除；
2. **只做再导出，不复制实现**：每个名字都是 ``from ... import name as name``，
   与源对象 ``is`` 同一（打补丁 / 注入 / 类型判定都不会因门面而错位）；
3. ``PLUGIN_SDK_VERSION`` 是这一面的代次：只有破坏性变更（改名 / 语义变化 /
   移除）才递增，常规新增能力不递增。

业务域能力（身份域 / 通知域 / 审批域的少量符号）走 PEP 562 惰性解析：框架层
``common`` 只能经 ``common/contracts.py`` 消费业务 app（跨 app import 门禁），
因此这些名字在**首次访问**时才解析，取到的仍是源模块的同一对象。
"""

from typing import Any

from common.celery.decorator import register_as_period_task as register_as_period_task
from common.contracts import register_contract as register_contract
from common.contracts import unregister_contract as unregister_contract
from common.core.approval import ApprovalRequired as ApprovalRequired
from common.core.capability import CapabilityRecord as CapabilityRecord
from common.core.capability import capability as capability
from common.core.capability import get_capability as get_capability
from common.core.capability import get_capability_record as get_capability_record
from common.core.capability import list_capabilities as list_capabilities
from common.core.capability import register_capability as register_capability
from common.core.capability import reset_capabilities as reset_capabilities
from common.core.capability import unregister_capability as unregister_capability
from common.core.events import DomainEvent as DomainEvent
from common.core.events import EventHandlerRegistration as EventHandlerRegistration
from common.core.events import emit_event as emit_event
from common.core.events import list_event_handlers as list_event_handlers
from common.core.events import register_event_handler as register_event_handler
from common.core.events import reset_event_handlers as reset_event_handlers
from common.core.events import unregister_event_handler as unregister_event_handler
from common.core.filter import BaseFilterSet as BaseFilterSet
from common.core.models import DbAuditModel as DbAuditModel
from common.core.modelset import BaseModelSet as BaseModelSet
from common.core.modelset import SearchColumnsAction as SearchColumnsAction
from common.core.modelset import SearchFieldsAction as SearchFieldsAction
from common.core.modules import CORE as CORE
from common.core.modules import OPTIONAL as OPTIONAL
from common.core.modules import STANDARD as STANDARD
from common.core.modules import ModuleSpec as ModuleSpec
from common.core.package import MANIFEST_SCHEMA_VERSION as MANIFEST_SCHEMA_VERSION
from common.core.package import PackageManifest as PackageManifest
from common.core.package import load_package_manifest as load_package_manifest
from common.core.package import validate_package_manifest as validate_package_manifest
from common.core.package.contracts import ContractEntry as ContractEntry
from common.core.package.contracts import ContractProvider as ContractProvider
from common.core.package.contracts import ContractRequirement as ContractRequirement
from common.core.package.contracts import ContractResolution as ContractResolution
from common.core.package.contracts import resolve_contracts as resolve_contracts
from common.core.pagination import DynamicPageNumber as DynamicPageNumber
from common.core.permission_meta import shared_permissions as shared_permissions
from common.core.serializers import BaseModelSerializer as BaseModelSerializer
from common.utils import get_logger as get_logger

#: 插件 SDK 稳定面的代次（破坏性变更才递增；常规新增能力不递增）。
PLUGIN_SDK_VERSION = "1"

#: 惰性导出表：名字 → 提供方模块。业务域符号不在此模块级 import，
#: 保持框架层「业务消费统一经 contracts 缝」的方向约束；首次访问后缓存进模块 globals。
_LAZY_EXPORTS: dict[str, str] = {
    # 匿名写端点的人机校验入口（场景 / 动作常量见 captcha.const）
    "require_human": "identity.utils.auth.captcha",
    # 通知扇出任务：插件自带消息类型时用它异步投递
    "publish_task": "notifications.notifications",
    # 审批终态回写：回写函数本身在插件 config.py 的 APPROVAL_BIZ_SYNCERS 声明，
    # 这里只导出解析入口（自测 / 诊断用）
    "get_biz_syncer": "approval.biz_sync",
}

#: 稳定面清单 = 模块级再导出 + 惰性导出表（后者经 ``*`` 展开，不重复抄名字）。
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
    "get_capability",
    "get_capability_record",
    "get_logger",
    "list_capabilities",
    "list_event_handlers",
    "load_package_manifest",
    "register_as_period_task",
    "register_capability",
    "register_contract",
    "register_event_handler",
    "reset_capabilities",
    "reset_event_handlers",
    "resolve_contracts",
    "shared_permissions",
    "unregister_capability",
    "unregister_contract",
    "unregister_event_handler",
    "validate_package_manifest",
    *_LAZY_EXPORTS,
]


def __getattr__(name: str) -> Any:
    """惰性解析 ``_LAZY_EXPORTS`` 中的业务域符号（PEP 562）。

    只在首次访问时 import 提供方并缓存同一对象；未收录名字仍抛
    ``AttributeError``——稳定面不因属性访问而扩大。
    """
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
            "（插件 SDK 稳定面未收录该名字；新能力请在内核登记后加到这里）"
        )
    from importlib import import_module

    value = getattr(import_module(module_path), name)
    globals()[name] = value  # 首次访问后缓存为模块属性
    return value
