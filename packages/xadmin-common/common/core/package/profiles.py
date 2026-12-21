#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""官方包包级 profile 快捷档（``PACKAGE_PROFILE``）：合并、校验与 CLI 展示辅助。

profile 映射与解析的唯一事实源在 :mod:`common.core.package.availability`
（``PACKAGE_PROFILES`` / ``resolve_package_profile`` / ``profile_env``），本模块补充：

- ``merge_package_disable``：profile 展开结果与显式 ``PACKAGE_DISABLE`` 取并集（去重保序）；
- ``validate_package_profile``：按官方清单复用 ``assemble_installed_apps`` 的装配期名单校验。

profile 名：``full``（默认 / 留空）、``standard``（禁用 ``open_platform``、``integrations``）、
``minimal``（禁用全部 10 个 ``backend.assembly=optional`` 官方包）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from .availability import (
    DEFAULT_PACKAGE_PROFILE as DEFAULT_PACKAGE_PROFILE,
)
from .availability import (
    PACKAGE_PROFILES as PACKAGE_PROFILES,
)
from .availability import (
    _normalize_profile_name,
)
from .availability import (
    list_package_profiles as list_package_profiles,
)
from .availability import (
    profile_env as profile_env,
)
from .availability import (
    resolve_package_profile as resolve_package_profile,
)

if TYPE_CHECKING:
    from .models import PackageManifest

_SPLIT_PATTERN = re.compile(r"[,\s]+")


def _normalize_disabled(disabled_packages: Iterable[str] | str | None) -> tuple[str, ...]:
    """显式禁用名单归一：去空白、去重、保序；字符串按逗号 / 空白切分。"""

    if disabled_packages is None:
        return ()
    items = [disabled_packages] if isinstance(disabled_packages, str) else disabled_packages
    return tuple(dict.fromkeys(part for item in items for part in _SPLIT_PATTERN.split(str(item)) if part))


def merge_package_disable(
    profile: str | None,
    disabled_packages: Iterable[str] | str | None = None,
) -> list[str]:
    """把 profile 展开为禁用清单并与显式 ``PACKAGE_DISABLE`` 取并集（去重保序）。

    ``profile`` 为空（默认）时原样返回 ``disabled_packages``（列表不复制，行为完全不变）；
    非空时先校验 profile 合法性（未知值在 settings 导入期 fail-fast），再返回合并后的列表。
    """

    if not _normalize_profile_name(profile):
        if disabled_packages is None:
            return []
        if isinstance(disabled_packages, list):
            return disabled_packages
        return list(_normalize_disabled(disabled_packages))
    profile_ids = resolve_package_profile(str(profile))
    explicit = _normalize_disabled(disabled_packages)
    return list(dict.fromkeys((*profile_ids, *explicit)))


def validate_package_profile(name: str, manifests: Sequence[PackageManifest]) -> tuple[str, ...]:
    """校验 profile 在给定官方清单下的装配合法性并返回其禁用包 id 元组。

    复用 ``assemble_installed_apps`` 的 ``PACKAGE_DISABLE`` 校验口径（核心段装配视角）：
    禁用项必须是合法 ``backend.assembly=optional`` 官方包，且不得有已装配核心段包的
    ``requires`` 命中；非法即抛同口径 ``ImproperlyConfigured``。
    """

    from .assembly import assemble_installed_apps

    disabled = resolve_package_profile(name)
    assemble_installed_apps(manifests, [], disabled_packages=disabled)
    return disabled
