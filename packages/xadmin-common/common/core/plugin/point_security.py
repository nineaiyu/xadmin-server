#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""敏感扩展点宿主显式开启校验（强能力点默认拒绝第三方插件注册）.

``core.auth.policy``（拒绝可作用于超管）与 ``core.http.interceptor``（可短路 / 改写任意响应）
属于全局强能力扩展点：第三方插件即使持有 ``extension.register`` 授权，未获宿主显式开启也不得
注册贡献；宿主可在部署层通过 ``XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS``（环境变量或同名
Django settings 项）按点放行，``builtin`` 信任等级与 ``PermissionPolicy(dev_mode=True)`` 的
本地调试上下文免开关。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from common.core.plugin.permissions import PluginPermissionError, PluginSecurityContext
from common.core.plugin.standard_points import AUTH_POLICY_POINT, HTTP_INTERCEPTOR_POINT
from common.settings_contract import kernel_setting

if TYPE_CHECKING:
    from common.core.plugin.extension_points import ExtensionPointRegistry

#: 宿主显式开启敏感扩展点的环境变量 / Django settings 项名（逗号或空白分隔）
SENSITIVE_EXTENSION_POINTS_ENV = "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS"

#: 内置需宿主显式开启的敏感扩展点集合（metadata 未声明时的兜底）
HOST_OPT_IN_POINTS: frozenset[str] = frozenset({AUTH_POLICY_POINT, HTTP_INTERCEPTOR_POINT})


def enabled_sensitive_points() -> frozenset[str]:
    """读取宿主显式开启的敏感扩展点集合（环境变量 + Django settings，懒读取）。"""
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
    if spec is None or not is_host_opt_in_point(spec):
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
