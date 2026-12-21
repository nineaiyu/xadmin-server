#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件源对外序列化（不含明文 Token，只回显已配置与掩码态）."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .sources import SENSITIVE_CONFIG_KEYS, source_stale, token_configured

__all__ = ["serialize_source"]


def _public_config(source: Any) -> dict[str, Any]:
    config = getattr(source, "config", None)
    if not isinstance(config, dict):
        return {}
    return {str(key): value for key, value in config.items() if str(key).strip().lower() not in SENSITIVE_CONFIG_KEYS}


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return ""


def serialize_source(source: Any) -> dict[str, Any]:
    """源对外序列化（只给 ``token_configured`` / 掩码态与刷新状态，绝不回显 Token 明文）。"""

    configured = token_configured(source)
    return {
        "id": source.id,
        "name": source.name,
        "source_type": source.source_type,
        "url": source.url,
        "config": _public_config(source),
        "token_configured": configured,
        "token_masked": "******" if configured else "",
        "enabled": bool(source.enabled),
        "allow_private_network": bool(source.allow_private_network),
        "is_system": bool(source.is_system),
        "priority": int(source.priority),
        "etag": source.etag,
        "last_modified": source.last_modified,
        "last_refreshed_at": _iso(source.last_refreshed_at),
        "last_error": source.last_error,
        "stale": source_stale(source),
        "created_at": _iso(source.created_at),
        "updated_at": _iso(source.updated_at),
    }
