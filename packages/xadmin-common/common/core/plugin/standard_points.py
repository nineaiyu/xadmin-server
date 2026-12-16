#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""标准扩展点目录（扩展点体系内置场景）.

定义一批覆盖常用场景的标准扩展点（常量 ID 供消费方引用，``STANDARD_EXTENSION_POINTS``
供文档 / CLI 枚举），模块导入时自动幂等登记到默认注册表；``register_standard_points``
可对任意注册表显式登记（已存在同定义则跳过、定义不同则覆盖并保留同点贡献）。

与现有统一能力注册表（``common.core.capability``）的对应关系（存量能力名保持不变，本目录
提供向前兼容的标准点命名，供后续迁移逐步收口，不做跨 app 改动）：

- ``notifications.backends.specs`` 的 ``notification.channel.<code>`` ↔ ``core.notification.channel``
- ``ai.services.actions.ai_registry`` 的 ``ai.action.<key>`` ↔ ``core.ai.action``
- ``approval.services.approval_flow.biz`` 的 ``approval.biz_renderer.<biz_type>``
  ↔ ``core.approval.biz_renderer``
"""

from typing import Any

from common.core.plugin.extension_points import (
    ExtensionPointRegistry,
    ExtensionPointSpec,
    get_extension_registry,
)

LIFECYCLE_HOOK_POINT = "core.lifecycle.hook"
AUTH_POLICY_POINT = "core.auth.policy"
SEARCH_PROVIDER_POINT = "core.search.provider"
EXPORT_FORMATTER_POINT = "core.data.export_formatter"
NOTIFICATION_CHANNEL_POINT = "core.notification.channel"
AI_ACTION_POINT = "core.ai.action"
APPROVAL_BIZ_RENDERER_POINT = "core.approval.biz_renderer"
MENU_PROVIDER_POINT = "core.menu.provider"
HTTP_INTERCEPTOR_POINT = "core.http.interceptor"

_STANDARD_SPECS: tuple[ExtensionPointSpec, ...] = (
    ExtensionPointSpec(
        point_id=LIFECYCLE_HOOK_POINT,
        version="1",
        category="lifecycle",
        description="插件生命周期钩子（install / enable / disable / uninstall / upgrade 等阶段）",
        error_policy="isolate",
        metadata={
            "hooks": ["install", "enable", "disable", "uninstall", "upgrade"],
            "contract": "provider(hook, context=None)",
        },
    ),
    ExtensionPointSpec(
        point_id=AUTH_POLICY_POINT,
        version="1",
        category="security",
        description="认证 / 授权策略扩展（任一贡献显式拒绝即拒绝，返回 None 表示弃权）",
        error_policy="collect",
        metadata={
            "decision_values": ["allow", "deny", "abstain"],
            "contract": "provider(subject, action, resource, context=None) -> bool | None",
        },
    ),
    ExtensionPointSpec(
        point_id=SEARCH_PROVIDER_POINT,
        version="1",
        category="search",
        description="全局搜索提供方（按查询返回命中项，多个提供方结果合并）",
        error_policy="isolate",
        metadata={"contract": "provider(query, context=None) -> iterable"},
    ),
    ExtensionPointSpec(
        point_id=EXPORT_FORMATTER_POINT,
        version="1",
        category="data",
        description="数据导出格式器（把数据集导出为指定格式的字节流 / 文件对象）",
        error_policy="isolate",
        metadata={"contract": "provider(dataset, options=None, context=None) -> bytes | stream"},
    ),
    ExtensionPointSpec(
        point_id=NOTIFICATION_CHANNEL_POINT,
        version="1",
        category="notification",
        description="通知渠道扩展（渲染与投递通知；对应能力名前缀 notification.channel.）",
        error_policy="isolate",
        metadata={"capability_prefix": "notification.channel.", "contract": "provider(notice, context=None)"},
    ),
    ExtensionPointSpec(
        point_id=AI_ACTION_POINT,
        version="1",
        category="ai",
        description="AI 受限动作扩展（声明参数 / 权限 / 审批；对应能力名前缀 ai.action.）",
        error_policy="isolate",
        metadata={"capability_prefix": "ai.action.", "contract": "provider(params, context=None)"},
    ),
    ExtensionPointSpec(
        point_id=APPROVAL_BIZ_RENDERER_POINT,
        version="1",
        category="approval",
        description="审批业务渲染器（按 biz_type 渲染业务单；对应能力名前缀 approval.biz_renderer.）",
        error_policy="isolate",
        metadata={
            "capability_prefix": "approval.biz_renderer.",
            "contract": "provider(instance, context=None)",
        },
    ),
    ExtensionPointSpec(
        point_id=MENU_PROVIDER_POINT,
        version="1",
        category="menu",
        description="动态菜单提供方（在种子菜单之上补充运行期菜单项）",
        error_policy="isolate",
        metadata={"contract": "provider(user, context=None) -> iterable"},
    ),
    ExtensionPointSpec(
        point_id=HTTP_INTERCEPTOR_POINT,
        version="1",
        category="http",
        description="HTTP 请求 / 响应拦截器（鉴权、审计、头改写等横切逻辑）",
        error_policy="isolate",
        metadata={"contract": "provider(request, context=None)"},
    ),
)

#: 标准扩展点声明映射（point_id → 声明快照；供文档 / CLI 枚举）
STANDARD_EXTENSION_POINTS: dict[str, ExtensionPointSpec] = {spec.point_id: spec for spec in _STANDARD_SPECS}


def restore_standard_point(registry: ExtensionPointRegistry, point_id: str) -> bool:
    """把单个标准点写入指定注册表（幂等；定义不同时覆盖并保留同点贡献）。"""
    spec = STANDARD_EXTENSION_POINTS.get(point_id)
    if spec is None:
        return False
    existing = registry.get(point_id)
    if existing == spec:
        return True
    registry.define(
        point_id,
        version=spec.version,
        category=spec.category,
        description=spec.description,
        error_policy=spec.error_policy,
        metadata=dict(spec.metadata),
        replace=existing is not None,
    )
    return True


def register_standard_points(registry: ExtensionPointRegistry | None = None) -> dict[str, ExtensionPointSpec]:
    """幂等登记全部标准扩展点（默认写入进程级默认注册表），返回标准声明映射拷贝。"""
    target = registry if registry is not None else get_extension_registry()
    for point_id in STANDARD_EXTENSION_POINTS:
        restore_standard_point(target, point_id)
    return dict(STANDARD_EXTENSION_POINTS)


def describe_standard_points() -> dict[str, dict[str, Any]]:
    """标准扩展点摘要（JSON 友好：按 ``point_id`` 升序）。"""
    return {
        point_id: {
            "version": spec.version,
            "category": spec.category,
            "description": spec.description,
            "error_policy": spec.error_policy,
            "metadata": dict(spec.metadata),
        }
        for point_id, spec in sorted(STANDARD_EXTENSION_POINTS.items())
    }


register_standard_points()
