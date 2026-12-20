#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""宿主服务可见性校验 mixin（从 ``container`` 拆出以控制单文件行数）."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from common.core.plugin.service_errors import Token, _validate_token


class PluginVisibilityMixin:
    """按 ``metadata.plugin_accessible`` 判定宿主服务是否可被插件解析并列出 token."""

    _lock: Any
    _descriptors: dict[Any, Any]

    def is_plugin_accessible(self, token: Any) -> bool:
        """服务是否允许插件上下文解析（metadata.plugin_accessible=True；缺省拒绝）。"""
        key = _validate_token(token)
        with self._lock:
            descriptor = self._descriptors.get(key)
        return descriptor is not None and descriptor.metadata.get("plugin_accessible") is True

    def plugin_service_metadata(self, token: Any) -> Mapping[str, Any] | None:
        """返回宿主服务描述符元数据（未注册返回 ``None``）。"""
        key = _validate_token(token)
        with self._lock:
            descriptor = self._descriptors.get(key)
        return None if descriptor is None else descriptor.metadata

    def plugin_accessible_tokens(self) -> tuple[Token, ...]:
        """当前允许插件解析的宿主服务 token 列表（按登记序）。"""
        with self._lock:
            return tuple(k for k, d in self._descriptors.items() if d.metadata.get("plugin_accessible") is True)
