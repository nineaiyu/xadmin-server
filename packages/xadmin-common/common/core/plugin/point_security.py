#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""敏感扩展点宿主显式开启校验与宿主保留点治理.

``core.auth.policy``（拒绝可作用于超管）、``core.http.interceptor``（可短路 / 改写任意响应）与
``core.menu.provider``（注入路由菜单树）属于强能力扩展点：第三方插件即使持有 ``extension.register``
授权，未获宿主显式开启也不得注册贡献；宿主可在部署层通过
``XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS``（环境变量或同名 Django settings 项）按点放行，
``builtin`` 信任等级与 ``PermissionPolicy(dev_mode=True)`` 的本地调试上下文免开关。
同时约束插件侧扩展点定义：标准扩展点 / 宿主保留元数据不可被插件覆盖，撤销时按快照完整恢复。
"""

from __future__ import annotations

import copy
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from common.core.package.issue_codes import CODE_HOST_POINT_PROTECTED, CODE_RESERVED_METADATA
from common.core.plugin.extension_point_models import ExtensionPointError, ExtensionPointSpec
from common.core.plugin.permissions import PluginPermissionError, PluginSecurityContext
from common.core.plugin.standard_points import (
    AUTH_POLICY_POINT,
    HTTP_INTERCEPTOR_POINT,
    MENU_PROVIDER_POINT,
    STANDARD_EXTENSION_POINTS,
)
from common.settings_contract import kernel_setting
from common.utils import get_logger

logger = get_logger(__name__)

if TYPE_CHECKING:
    from common.core.plugin.extension_points import ExtensionPointRegistry

#: 宿主显式开启敏感扩展点的环境变量 / Django settings 项名（逗号或空白分隔）
SENSITIVE_EXTENSION_POINTS_ENV = "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS"

#: 内置需宿主显式开启的敏感扩展点集合（metadata 未声明时的兜底）
HOST_OPT_IN_POINTS: frozenset[str] = frozenset({AUTH_POLICY_POINT, HTTP_INTERCEPTOR_POINT, MENU_PROVIDER_POINT})

#: 宿主治理保留的扩展点元数据键（插件侧 define 不得写入 / 覆盖）
HOST_RESERVED_METADATA_KEYS: frozenset[str] = frozenset({"execution", "security", "host_owned"})


def enabled_sensitive_points() -> frozenset[str]:
    """读取宿主显式开启的敏感扩展点集合（环境变量 + Django settings，懒读取）.

    每次调用重读配置：应急旁路 / opt-in 即时生效是有意特性（与启动期解析的模块 / 路由开关
    口径区分），不支持运行期热更的开关另行注明。
    """
    names: set[str] = set()
    raw = os.environ.get(SENSITIVE_EXTENSION_POINTS_ENV, "")
    names.update(item for item in raw.replace(",", " ").split() if item)
    try:
        value = kernel_setting("XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS")
    except Exception:  # noqa: BLE001 Django 未配置时忽略配置项读取异常
        value = None
    if isinstance(value, str):
        names.update(item for item in value.replace(",", " ").split() if item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        names.update(str(item).strip() for item in value if str(item).strip())
    return frozenset(names)


def _spec_host_opt_in(spec: Any) -> bool:
    """从扩展点声明 metadata.security.host_opt_in 或内置敏感点集合判定。"""
    metadata = getattr(spec, "metadata", None)
    security = metadata.get("security") if isinstance(metadata, Mapping) else None
    if isinstance(security, Mapping) and security.get("host_opt_in") is True:
        return True
    return getattr(spec, "point_id", None) in HOST_OPT_IN_POINTS


def is_host_opt_in_point(spec_or_point: Any) -> bool:
    """判断扩展点（声明对象或 point_id）是否属于需要宿主显式开启的敏感点。"""
    if isinstance(spec_or_point, str):
        if spec_or_point in HOST_OPT_IN_POINTS:
            return True
        from common.core.plugin.extension_points import get_extension_registry

        return _spec_host_opt_in(get_extension_registry().get(spec_or_point))
    return _spec_host_opt_in(spec_or_point)


def _reserved_metadata_keys(metadata: Any) -> list[str]:
    if not isinstance(metadata, Mapping):
        return []
    return sorted(str(key) for key in HOST_RESERVED_METADATA_KEYS if key in metadata)


def ensure_point_definition_allowed(point_id: Any, metadata: Any = None, existing: Any = None) -> None:
    """插件上下文定义扩展点治理校验：标准点 / 宿主保留元数据禁止插件定义或覆盖。"""
    if not isinstance(point_id, str):
        return
    existing_metadata = getattr(existing, "metadata", None)
    canonical = getattr(existing, "point_id", None)
    if (
        point_id in STANDARD_EXTENSION_POINTS
        or canonical in STANDARD_EXTENSION_POINTS
        or _reserved_metadata_keys(existing_metadata)
    ):
        raise ExtensionPointError(
            f"扩展点 {point_id!r} 由宿主保留（host_point_protected），插件不可定义或覆盖（{CODE_HOST_POINT_PROTECTED}）",
            CODE_HOST_POINT_PROTECTED,
            reason="host_point_protected",
        )
    reserved = _reserved_metadata_keys(metadata)
    if reserved:
        raise ExtensionPointError(
            f"扩展点 {point_id!r} 的元数据包含宿主保留键（reserved_metadata）：{', '.join(reserved)}（{CODE_RESERVED_METADATA}）",
            CODE_RESERVED_METADATA,
            reason="reserved_metadata",
        )


def snapshot_point_spec(spec: ExtensionPointSpec) -> ExtensionPointSpec:
    """生成扩展点声明的独立快照（含 stability 与深拷贝 metadata，供撤销恢复）。"""
    return ExtensionPointSpec(
        point_id=spec.point_id,
        version=spec.version,
        category=spec.category,
        description=spec.description,
        error_policy=spec.error_policy,
        metadata=copy.deepcopy(dict(spec.metadata)),
        stability=spec.stability,
    )


def restore_point_spec(registry: ExtensionPointRegistry, spec: ExtensionPointSpec) -> None:
    """按快照完整恢复扩展点声明（含 stability；覆盖写入，保留同点贡献）。"""
    registry.define(
        spec.point_id,
        version=spec.version,
        category=spec.category,
        description=spec.description,
        error_policy=spec.error_policy,
        metadata=copy.deepcopy(dict(spec.metadata)),
        stability=spec.stability,
        replace=True,
    )


def discard_extension_execution_state(
    point_id: str,
    contribution_id: str,
    *,
    sandbox_manager: Any = None,
) -> None:
    """撤销贡献后惰性清理扩展点沙箱执行状态（缺失 / 失败只记录，不阻断清理）。

    同时清理显式管理器（插件运行时管理器自定义沙箱）与进程级默认管理器：前者由插件上下文
    注入，后者覆盖默认扩展门面执行的路径。
    """
    if sandbox_manager is not None:
        try:
            from common.core.plugin.sandbox import SandboxManager, discard_sandbox_state
        except ImportError:  # pragma: no cover - 内核模块不可用
            pass
        else:
            if isinstance(sandbox_manager, SandboxManager) or callable(getattr(sandbox_manager, "discard", None)):
                key = f"extension.{point_id}.{contribution_id or '_'}"
                try:
                    discard_sandbox_state(sandbox_manager, key, prefix=False)
                except Exception:  # noqa: BLE001 执行状态清理失败不得阻断插件清理
                    logger.warning(
                        "清理插件沙箱执行状态失败：point=%s cid=%s", point_id, contribution_id, exc_info=True
                    )
    try:
        from common.core.plugin import hub
    except ImportError:
        logger.debug("扩展点 hub 不可用，跳过清理执行状态：point=%s cid=%s", point_id, contribution_id)
        return
    discard = getattr(hub, "discard_extension_execution_state", None)
    if not callable(discard):
        logger.debug("未提供 discard_extension_execution_state，跳过清理：point=%s cid=%s", point_id, contribution_id)
        return
    try:
        discard(point_id, contribution_id)
    except Exception:  # noqa: BLE001 执行状态清理失败不得阻断插件清理
        logger.warning("清理扩展点执行状态失败：point=%s cid=%s", point_id, contribution_id, exc_info=True)


def unregister_extension_contribution(
    registry: Any,
    point_id: str,
    contribution_id: str,
    *,
    sandbox_manager: Any = None,
) -> bool:
    """撤销扩展点贡献并清理对应沙箱执行状态（撤销回调入口）。"""
    removed = registry.unregister(point_id, contribution_id)
    discard_extension_execution_state(point_id, contribution_id, sandbox_manager=sandbox_manager)
    return bool(removed)


def ensure_point_registration_allowed(
    context: PluginSecurityContext | None,
    point_id: Any,
    registry: ExtensionPointRegistry | None = None,
) -> None:
    """校验插件上下文是否允许注册该扩展点贡献（敏感点未获宿主开启时抛越权错误）。"""
    if not isinstance(point_id, str) or not point_id:
        return
    if registry is not None:
        spec = registry.get(point_id)
    else:
        from common.core.plugin.extension_points import get_extension_registry

        spec = get_extension_registry().get(point_id)
    sensitive = is_host_opt_in_point(spec) if spec is not None else point_id in HOST_OPT_IN_POINTS
    if not sensitive:
        return
    if context is None:
        return
    if getattr(context, "trust_level", "") == "builtin":
        return
    metadata = getattr(context, "metadata", None)
    if isinstance(metadata, Mapping) and metadata.get("dev_mode") is True:
        return
    if point_id in enabled_sensitive_points():
        return
    package_id = str(getattr(context, "package_id", "") or "")
    raise PluginPermissionError(
        point_id,
        package_id,
        message=(
            f"插件 {package_id or '<unknown>'} 越权注册敏感扩展点 {point_id!r}："
            f"敏感扩展点需要宿主显式开启（设置 {SENSITIVE_EXTENSION_POINTS_ENV}）（{PluginPermissionError.code}）"
        ),
    )
