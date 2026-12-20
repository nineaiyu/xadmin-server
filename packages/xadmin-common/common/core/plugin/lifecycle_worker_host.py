#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""``xadmin_host`` 宿主 API 代理模块构造（仅标准库；worker 脚本与包导入共用）.

所有方法只做参数形状校验并经传入的 ``host_call`` 同步 RPC 调用宿主；真实权限校验、
注册与数据访问都在宿主进程完成。``host_call`` 由 worker 服务端动态解析当前
``lifecycle_worker_server._host_call``，便于测试替换与协议主循环进入后绑定。
"""

from __future__ import annotations

import types
from collections.abc import Callable, Mapping
from typing import Any

HostCall = Callable[[str, dict[str, Any] | None], Any]


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空字符串")
    return value


def _host_emit_event(host_call: HostCall, name: str, payload: Any = None, version: str = "1") -> int:
    """广播领域事件（宿主权限 ``event.publish``），返回成功投递的订阅方数量。"""
    _require_text(name, "emit_event 的 name")
    _require_text(version, "emit_event 的 version")
    return int(host_call("emit_event", {"name": name, "payload": payload, "version": version}))


def _host_register_extension(
    host_call: HostCall,
    point_id: str,
    contribution_id: str,
    handler: str,
    *,
    priority: int = 0,
    version: str = "1",
    metadata: dict[str, Any] | None = None,
    replace: bool = False,
) -> Any:
    """登记扩展点贡献（宿主权限 ``extension.register``；``handler`` 为入口模块顶层函数名）。"""
    _require_text(point_id, "register_extension 的 point_id")
    _require_text(contribution_id, "register_extension 的 contribution_id")
    _require_text(handler, "register_extension 的 handler（入口模块顶层函数名）")
    return host_call(
        "register_extension",
        {
            "point_id": point_id,
            "contribution_id": contribution_id,
            "handler": handler,
            "priority": priority,
            "version": version,
            "metadata": metadata,
            "replace": replace,
        },
    )


def _host_provide_capability(
    host_call: HostCall,
    name: str,
    provider: str,
    *,
    version: str = "1",
    metadata: dict[str, Any] | None = None,
    replace: bool = False,
) -> Any:
    """登记能力（宿主权限 ``capability.register``；``provider`` 为入口模块顶层函数名）。"""
    _require_text(name, "provide_capability 的 name")
    _require_text(provider, "provide_capability 的 provider（入口模块顶层函数名）")
    return host_call(
        "provide_capability",
        {"name": name, "provider": provider, "version": version, "metadata": metadata, "replace": replace},
    )


def _host_get_config(host_call: HostCall, key: str | None = None, default: Any = None) -> Any:
    """读取插件上下文 / 清单摘要（宿主权限 ``settings.read``；不返回配置值，读配置值用 get_setting）."""
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError("get_config 的 key 必须是非空字符串或 None")
    return host_call("get_config", {"key": key, "default": default})


def _host_get_setting(host_call: HostCall, key: str) -> Any:
    """按本包 settingsSchema 声明的键读取生效配置值（库中保存值 / env 回退 / 默认值；权限 ``settings.read``）."""
    _require_text(key, "get_setting 的 key")
    return host_call("get_setting", {"key": key})


def _host_storage_get(host_call: HostCall, collection: str, key: str, default: Any = None) -> Any:
    """读取本包存储记录（权限 ``data.read``）；不存在返回 ``default``."""
    _require_text(collection, "storage_get 的 collection")
    _require_text(key, "storage_get 的 key")
    return host_call("storage_get", {"collection": collection, "key": key, "default": default})


def _host_storage_set(host_call: HostCall, collection: str, key: str, value: Any) -> Any:
    """写入本包存储记录（权限 ``data.write``；``value`` 须为 JSON 对象）."""
    _require_text(collection, "storage_set 的 collection")
    _require_text(key, "storage_set 的 key")
    if not isinstance(value, dict):
        raise ValueError("storage_set 的 value 必须是 JSON 对象（dict）")
    return host_call("storage_set", {"collection": collection, "key": key, "value": value})


def _host_storage_delete(host_call: HostCall, collection: str, key: str) -> Any:
    """删除本包存储记录（权限 ``data.write``），返回是否确有删除."""
    _require_text(collection, "storage_delete 的 collection")
    _require_text(key, "storage_delete 的 key")
    return host_call("storage_delete", {"collection": collection, "key": key})


def _host_storage_list(host_call: HostCall, collection: str, limit: int = 100, offset: int = 0) -> Any:
    """分页列出本包集合记录（权限 ``data.read``），返回 ``[{"key", "data"}]``."""
    _require_text(collection, "storage_list 的 collection")
    return host_call("storage_list", {"collection": collection, "limit": limit, "offset": offset})


def _host_translate(host_call: HostCall, key: str, default: str | None = None, language: str | None = None) -> Any:
    """翻译本包 locales 词条（只读、无敏感权限；缺失回退 ``default`` / ``key``）."""
    _require_text(key, "translate 的 key")
    if default is not None and not isinstance(default, str):
        raise ValueError("translate 的 default 必须是字符串或 None")
    if language is not None and not isinstance(language, str):
        raise ValueError("translate 的 language 必须是字符串或 None")
    return host_call("translate", {"key": key, "default": default, "language": language})


def _host_register_menu(
    host_call: HostCall,
    menus: Any,
    contribution_id: str | None = None,
    priority: int = 0,
    replace: bool = False,
) -> Any:
    """登记静态菜单节点贡献（宿主权限 ``extension.register``），返回贡献 id。"""
    if not isinstance(menus, (Mapping, list, tuple)):
        raise ValueError("register_menu 的 menus 必须是 JSON 对象或对象数组")
    if contribution_id is not None:
        _require_text(contribution_id, "register_menu 的 contribution_id")
    normalized = dict(menus) if isinstance(menus, Mapping) else list(menus)
    params = {"menus": normalized, "contribution_id": contribution_id, "priority": priority, "replace": replace}
    return host_call("register_menu", params)


def _host_register_route(
    host_call: HostCall,
    pattern: str,
    handler: str,
    methods: list[str] | None = None,
    name: str = "",
    metadata: dict[str, Any] | None = None,
    replace: bool = False,
) -> Any:
    """登记 runtime HTTP 路由（宿主权限 ``route.register``）；``handler`` 为入口模块顶层函数名。"""
    _require_text(pattern, "register_route 的 pattern")
    _require_text(handler, "register_route 的 handler（入口模块顶层函数名）")
    normalized_methods = list(methods) if methods is not None else None
    params = {
        "pattern": pattern,
        "handler": handler,
        "methods": normalized_methods,
        "name": name,
        "metadata": metadata,
        "replace": replace,
    }
    return host_call("register_route", params)


def build_host_module(host_call: HostCall) -> types.ModuleType:
    """构造 ``xadmin_host`` 模块对象（绑定到给定 RPC 调用器）."""
    module = types.ModuleType("xadmin_host")
    module.__doc__ = (
        "xadmin 子进程插件的宿主 API 代理（由 worker 注入，所有调用经宿主权限校验）："
        "emit_event / register_extension / provide_capability / register_menu / register_route / "
        "get_config（上下文摘要）/ get_setting（按 settingsSchema 读配置值）/ "
        "storage_get / storage_set / storage_delete / storage_list / translate / host_call。"
    )
    module.__dict__.update(
        {
            "host_call": host_call,
            "emit_event": lambda name, payload=None, version="1": _host_emit_event(host_call, name, payload, version),
            "register_extension": lambda point_id, contribution_id, handler, **kw: _host_register_extension(
                host_call, point_id, contribution_id, handler, **kw
            ),
            "provide_capability": lambda name, provider, **kw: _host_provide_capability(
                host_call, name, provider, **kw
            ),
            "get_config": lambda key=None, default=None: _host_get_config(host_call, key, default),
            "get_setting": lambda key: _host_get_setting(host_call, key),
            "storage_get": lambda collection, key, default=None: _host_storage_get(host_call, collection, key, default),
            "storage_set": lambda collection, key, value: _host_storage_set(host_call, collection, key, value),
            "storage_delete": lambda collection, key: _host_storage_delete(host_call, collection, key),
            "storage_list": lambda collection, limit=100, offset=0: _host_storage_list(
                host_call, collection, limit, offset
            ),
            "translate": lambda key, default=None, language=None: _host_translate(host_call, key, default, language),
            "register_menu": lambda menus, contribution_id=None, priority=0, replace=False: _host_register_menu(
                host_call, menus, contribution_id, priority, replace
            ),
            "register_route": lambda pattern, handler, methods=None, name="", metadata=None, replace=False: (
                _host_register_route(host_call, pattern, handler, methods, name, metadata, replace)
            ),
        }
    )
    return module
