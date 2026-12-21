#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""宿主托管扩展点贡献约定（内置 / 声明 / 运行期登记）。

标准域的宿主托管规格与插件贡献共用同一个扩展点注册表，但通过两类约定区分来源：

- ``contribution_id`` 统一以 ``xadmin.host.`` 开头，按 ``domain.origin.key`` 组成；
- ``metadata["origin"]`` 标明 ``builtin`` / ``declaration`` / ``runtime``。

普通插件经 ``PluginContext.register_extension`` / ``ExtensionHub.register`` 写入的贡献不带该
前缀与来源标记，因此不会被误判为内置或宿主托管条目。本模块只提供命名与判定辅助，不持有
任何注册表（权威存储始终是扩展点注册表）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

HOST_CONTRIBUTION_PREFIX = "xadmin.host."
HOST_ORIGIN_BUILTIN = "builtin"
HOST_ORIGIN_DECLARATION = "declaration"
HOST_ORIGIN_RUNTIME = "runtime"
HOST_ORIGINS: frozenset[str] = frozenset({HOST_ORIGIN_BUILTIN, HOST_ORIGIN_DECLARATION, HOST_ORIGIN_RUNTIME})


def host_contribution_id(domain: str, origin: str, key: str) -> str:
    """构造宿主托管贡献 id（``xadmin.host.<domain>.<origin>.<key>``）。"""
    return f"{HOST_CONTRIBUTION_PREFIX}{domain}.{origin}.{key}"


def host_contribution_origin(contribution: Any) -> str | None:
    """返回宿主托管贡献来源（``builtin`` / ``declaration`` / ``runtime``）；插件贡献返回 ``None``。"""
    contribution_id = getattr(contribution, "contribution_id", "")
    if not isinstance(contribution_id, str) or not contribution_id.startswith(HOST_CONTRIBUTION_PREFIX):
        return None
    metadata = getattr(contribution, "metadata", None)
    origin = metadata.get("origin") if isinstance(metadata, Mapping) else None
    return origin if isinstance(origin, str) and origin in HOST_ORIGINS else None


def is_host_contribution(contribution: Any) -> bool:
    """贡献是否由宿主托管（内置 / 声明 / 运行期登记）。"""
    return host_contribution_origin(contribution) is not None


def host_contributions[C](
    contributions: Iterable[C],
    origins: Iterable[str] | None = None,
) -> list[tuple[str, C]]:
    """按扩展点贡献序列筛出宿主托管条目（可选来源过滤），保留原顺序。"""
    allowed = frozenset(origins) if origins is not None else HOST_ORIGINS
    entries: list[tuple[str, C]] = []
    for contribution in contributions:
        origin = host_contribution_origin(contribution)
        if origin is not None and origin in allowed:
            entries.append((origin, contribution))
    return entries
