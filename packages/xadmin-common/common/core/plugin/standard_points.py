#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""标准扩展点目录（扩展点体系内置场景）.

定义一批覆盖常用场景的标准扩展点（常量 ID 供消费方引用，``STANDARD_EXTENSION_POINTS``
供文档 / CLI 枚举），模块导入时自动幂等登记到默认注册表；``register_standard_points``
可对任意注册表显式登记（已存在同定义则跳过、定义不同则覆盖并保留同点贡献）。

标准扩展点注册表是三域（通知渠道 / AI 动作 / 审批业务渲染器）的唯一权威源：内置清单、
应用声明与运行期登记以宿主托管贡献（``xadmin.host.<domain>.<origin>.<key>``，metadata 带
``origin``）写入标准点，插件贡献直接登记标准点，消费侧只读扩展点注册表。

成熟度分级（``stability``）：已由宿主真实业务消费点消费并带守护测试的点标记 ``stable``
（``core.lifecycle.hook`` → 生命周期事件广播；``core.search.provider`` → 全局搜索；
``core.menu.provider`` → 用户路由菜单树；``core.approval.biz_renderer`` → 审批实例业务摘要；
``core.http.interceptor`` → HTTP 中间件拦截；``core.auth.policy`` → 运行时权限判定；
``core.data.export_formatter`` → 同步/异步导出自定义格式；``core.ai.action`` → AI 动作注册表；
``core.notification.channel`` → 插件通知渠道渲染与投递）。``core.notification.channel`` 不扩
``BACKEND`` 枚举：贡献在消费侧经动态渠道解析（``PluginBackend``）走通渲染、订阅渠道清单与投递。
"""

import threading
from collections.abc import Callable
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
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 5000,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "hooks": ["install", "enable", "disable", "uninstall", "upgrade"],
            "contract": "provider(hook, context=None)",
            "consumers": ["common.core.plugin.lifecycle_events"],
        },
    ),
    ExtensionPointSpec(
        point_id=AUTH_POLICY_POINT,
        version="1",
        category="security",
        description="认证 / 授权策略扩展（任一贡献显式拒绝即拒绝，返回 None 表示弃权）",
        error_policy="collect",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 1000,
                "max_concurrency": 8,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "security": {
                "host_opt_in": True,
                "risk": "critical",
                "opt_in_env": "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS",
            },
            "decision_values": ["allow", "deny", "abstain"],
            "contract": "provider(subject, action, resource, context=None) -> bool | None",
            "context_keys": ["request", "view"],
            "permission_note": "任一贡献显式返回 False / 'deny' 即拒绝（含超管与白名单请求）；"
            "True / 'allow' / None / 'abstain' 不拒绝；贡献异常隔离",
            "consumers": ["common.core.permission.IsAuthenticated"],
        },
    ),
    ExtensionPointSpec(
        point_id=SEARCH_PROVIDER_POINT,
        version="1",
        category="search",
        description="全局搜索提供方（按查询返回命中分组，合并到内置分组之后）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 800,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "contract": "provider(query, context=None) -> iterable[group]",
            "result_schema": {
                "group": "dict(key, label, route, items, search_field?, total?)",
                "item": "dict(pk, text, meta)",
            },
            "context_keys": ["user", "scope", "permission_data", "request"],
            "permission_note": "页面权限门与数据权限门由提供方自行负责，宿主仅做结构校验与异常隔离",
            "consumers": ["system.search.run_global_search"],
        },
    ),
    ExtensionPointSpec(
        point_id=EXPORT_FORMATTER_POINT,
        version="1",
        category="data",
        description="数据导出格式器（把数据集导出为指定格式的字节流 / 文件对象）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 60000,
                "max_concurrency": 2,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "contract": "provider(dataset, options=None, context=None) -> bytes | stream",
            "metadata_keys": ["format", "mime", "suffix"],
            "context_keys": ["format", "request", "user"],
            "dataset_schema": {
                "queryset": "filtered queryset",
                "rows": "iterable[dict]（逐行序列化结果，与内置导出同源）",
                "fields": "list[str]（渲染字段名）",
                "titles": "list[str]（列标题）",
                "model": "model class | None",
                "request": "HttpRequest",
            },
            "result_schema": "bytes | bytearray | file-like(has read) | iterable[bytes]",
            "permission_note": "仅当 type 不是内置 xlsx/csv 且贡献 metadata.format（缺省用 contribution_id）"
            "匹配时消费；provider 异常返回可读 400 错误，不回落内置格式；同步 / 异步导出同一链路",
            "consumers": [
                "common.core.modelset.import_export.streaming.render_custom_export_response",
                "task.services._export.export_file_suffix",
                "task.services._export.mime_type_for",
            ],
        },
    ),
    # 渠道枚举（BACKEND）是序列化契约、运行期不扩枚举；扩展点贡献经动态解析走通渲染与投递。
    ExtensionPointSpec(
        point_id=NOTIFICATION_CHANNEL_POINT,
        version="1",
        category="notification",
        description="通知渠道扩展（唯一权威源：宿主托管规格 + 插件渠道贡献）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 10000,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "contract": "provider(notice, context=None)",
            "metadata_keys": [
                "code",
                "label",
                "renderer",
                "html",
                "account_field",
                "enable_setting",
                "user_selectable",
            ],
            "notice_schema": {
                "users": "list[User]（收件人列表）",
                "message_type": "str（消息类型，如 DifferentCityLoginMessage）",
                "msg": "dict(subject, message)（该渠道渲染后的正文）",
                "code": "str（渠道 code）",
            },
            "context_keys": ["code", "message_type", "contribution_id"],
            "result_schema": "忽略返回值（None 或任意对象均不参与投递判断）",
            "permission_note": "metadata.code 必填（正则 ^[a-z][a-z0-9_]*$，不得与内置渠道或已登记渠道冲突，"
            "否则跳过并告警）；renderer 缺省 get_text_msg，方法不存在时告警回退 get_common_msg；"
            "渠道规格合并进 all_channel_specs()（每次调用实时读取，卸载即生效）；"
            "provider 异常由宿主按渠道隔离，不影响其他渠道",
            "consumers": [
                "notifications.backends.specs.all_channel_specs",
                "notifications.backends.resolve_backend",
                "notifications.notifications.Message.get_backend_msg_mapper",
                "notifications.notifications.Message.send_msg",
                "notifications.views.notifications.MsgSubscriptionBackend.backends",
            ],
        },
    ),
    ExtensionPointSpec(
        point_id=AI_ACTION_POINT,
        version="1",
        category="ai",
        description="AI 受限动作扩展（声明参数 / 权限 / 审批；唯一权威源：宿主声明/运行期登记 + 插件贡献）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 30000,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "contract": "provider(params, context=None) -> dict(ok, detail?, data?)",
            "metadata_keys": [
                "key",
                "label",
                "description",
                "params",
                "modules",
                "required_visits",
                "requires_approval",
                "available",
                "catalog",
                "validate",
            ],
            "context_keys": ["user", "key", "contribution_id"],
            "result_schema": {"result": "dict(ok: bool, detail?: str, data?: dict)"},
            "permission_note": "贡献规格合并进 action_specs()（每次调用实时叠加，卸载即生效）；"
            "与声明 / 运行期登记 key 冲突 fail-fast；provider 异常隔离并返回可读失败结果",
            "consumers": ["ai.services.actions.ai_registry.action_specs"],
        },
    ),
    ExtensionPointSpec(
        point_id=APPROVAL_BIZ_RENDERER_POINT,
        version="1",
        category="approval",
        description="审批业务渲染器（按 biz_type 渲染业务单；唯一权威源：宿主内置/运行期登记 + 插件回退）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 3000,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "contract": "provider(instance, context=None) -> dict",
            "metadata_keys": ["biz_type"],
            "context_keys": ["biz_type"],
            "result_schema": {
                "summary": "dict(type, label, title, status, fields, missing)",
            },
            "permission_note": "标准扩展点为唯一权威源：宿主内置 / 运行期登记贡献优先于插件贡献，"
            "插件仅在宿主未登记同名渲染器时作为回退消费；异常隔离并按不可达降级",
            "consumers": ["approval.services.approval_flow.biz.biz_summary"],
        },
    ),
    ExtensionPointSpec(
        point_id=MENU_PROVIDER_POINT,
        version="1",
        category="menu",
        description="动态菜单提供方（在种子菜单树之上补充运行期菜单节点）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 3000,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "security": {
                "host_opt_in": True,
                "risk": "high",
                "opt_in_env": "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS",
            },
            "contract": "provider(user, context=None) -> iterable[node]",
            "result_schema": {
                "node": "dict(name, path, meta, pk?, component?, children?, count?)",
            },
            "context_keys": ["user"],
            "permission_note": "菜单可见性由提供方按 user 自行判定，宿主仅做结构校验与异常隔离",
            "consumers": ["system.views.user.routes.UserRoutesAPIView"],
        },
    ),
    ExtensionPointSpec(
        point_id=HTTP_INTERCEPTOR_POINT,
        version="1",
        category="http",
        description="HTTP 请求 / 响应拦截器（鉴权、审计、头改写等横切逻辑）",
        error_policy="isolate",
        stability="stable",
        metadata={
            "execution": {
                "executor": "hub",
                "timeout_ms": 2000,
                "max_concurrency": 4,
                "circuit_breaker_threshold": 5,
                "breaker_scope": "contribution",
            },
            "security": {
                "host_opt_in": True,
                "risk": "critical",
                "opt_in_env": "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS",
            },
            "contract": "provider(request, context=None)",
            "context_keys": ["phase", "response"],
            "phase_values": ["request", "response"],
            "permission_note": "请求阶段返回 HttpResponse 即短路返回；响应阶段可原地修改 response 或返回新的 "
            "HttpResponse 替换；贡献异常由宿主隔离，不影响主链路",
            "consumers": ["server.middleware.RuntimePluginHttpInterceptorMiddleware"],
        },
    ),
)

#: 标准扩展点声明映射（point_id → 声明快照；供文档 / CLI 枚举）
STANDARD_EXTENSION_POINTS: dict[str, ExtensionPointSpec] = {spec.point_id: spec for spec in _STANDARD_SPECS}

#: 已接线到宿主消费点的稳定标准扩展点集合（其余标准点为 experimental）
STABLE_EXTENSION_POINTS: frozenset[str] = frozenset(
    point_id for point_id, spec in STANDARD_EXTENSION_POINTS.items() if spec.stability == "stable"
)


#: 标准点内置贡献安装器（`reset_to_builtins` 清空贡献后重装；由宿主包导入期登记）
_BUILTIN_INSTALLERS: list[Callable[[], None]] = []
_BUILTIN_INSTALLERS_LOCK = threading.RLock()


def register_standard_point_builtin_installer(installer: Callable[[], None]) -> None:
    """登记标准点内置贡献安装器（幂等；仅默认注册表 reset 时调用）。"""
    if not callable(installer):
        raise TypeError(f"builtin installer must be callable, got {type(installer).__name__}")
    with _BUILTIN_INSTALLERS_LOCK:
        if installer not in _BUILTIN_INSTALLERS:
            _BUILTIN_INSTALLERS.append(installer)


def install_standard_point_builtins() -> None:
    """重装标准点内置贡献（供默认注册表 ``reset_to_builtins`` 调用）。"""
    with _BUILTIN_INSTALLERS_LOCK:
        installers = tuple(_BUILTIN_INSTALLERS)
    for installer in installers:
        installer()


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
        stability=spec.stability,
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
            "stability": spec.stability,
            "metadata": dict(spec.metadata),
        }
        for point_id, spec in sorted(STANDARD_EXTENSION_POINTS.items())
    }


register_standard_points()
