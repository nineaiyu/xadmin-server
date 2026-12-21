#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""包可用性：``PACKAGE_DISABLE`` 的唯一读取口（模块注册表与契约缝共用）。

被摘除的包不进 ``INSTALLED_APPS``，但代码仍在盘上、模块仍可 import——「摘除」要在
运行期真正生效，必须有两处配合，且都从本模块取同一份名单：

1. 模块注册表：被摘包的模块声明仍进入模块索引（保持 ``depends`` 可解析、遗留菜单可隐藏），
   但恒为停用，依赖它的非内核模块级联停用；
2. 契约缝（``common/contracts.py``）：提供方根包被摘除时解析为显式空实现，不再 import 真实代码。

名单的合法性（未知包 / 非 optional 装配 / 依赖冲突）在装配期 fail-fast
（``common/core/package/assembly.py``），本模块只做只读投影。
"""

from __future__ import annotations

import re
from typing import Any

from common.settings_contract import kernel_setting

#: 包级 profile 名 → 禁用的官方包 id（保序；单一事实源，settings / CLI / 安装器同源）
PACKAGE_PROFILES: dict[str, tuple[str, ...]] = {
    "full": (),
    "standard": ("open_platform", "integrations"),
    "minimal": (
        "open_platform",
        "integrations",
        "message",
        "dataset",
        "ai",
        "approval",
        "plugin_market",
        "ldap",
        "ops_monitor",
        "datamask",
    ),
}
#: 默认 profile（``PACKAGE_PROFILE`` 留空等价于 full，不改变既有装配）
DEFAULT_PACKAGE_PROFILE = "full"


def _normalize_profile_name(name: object) -> str:
    return str(name or "").strip().lower()


def list_package_profiles() -> tuple[str, ...]:
    """全部合法 profile 名（声明顺序：full → standard → minimal）。"""

    return tuple(PACKAGE_PROFILES)


def resolve_package_profile(name: str) -> tuple[str, ...]:
    """profile 名 → 禁用的官方包 id 元组；未知 profile 抛 ``ImproperlyConfigured``。"""

    normalized = _normalize_profile_name(name)
    if normalized not in PACKAGE_PROFILES:
        from django.core.exceptions import ImproperlyConfigured

        allowed = ", ".join(PACKAGE_PROFILES)
        raise ImproperlyConfigured(f"PACKAGE_PROFILE={name!r} 无效，可选值：{allowed}")
    return PACKAGE_PROFILES[normalized]


def profile_env(name: str) -> dict[str, str]:
    """profile → 可直接透传的环境变量：``PACKAGE_DISABLE`` / ``VITE_PACKAGE_DISABLE`` 逗号串。"""

    csv = ",".join(resolve_package_profile(name))
    return {"PACKAGE_DISABLE": csv, "VITE_PACKAGE_DISABLE": csv}


def _as_tuple(value: Any) -> tuple[str, ...]:
    """``PACKAGE_DISABLE`` 归一：列表 / 元组 / 逗号·空白分隔字符串 → 去空白的字符串元组。"""

    if value is None:
        return ()
    if isinstance(value, str):
        value = [item for item in re.split(r"[,\s]+", value) if item]
    return tuple(str(item).strip() for item in value if str(item).strip())


def configured_package_profile() -> str:
    """当前配置的包级 profile 名（空 = 未启用；读取口唯一）。

    每次读 settings、不缓存；Django 未配置时按「未启用」返回空串。
    """

    from django.core.exceptions import ImproperlyConfigured

    try:
        value = kernel_setting("PACKAGE_PROFILE")
    except ImproperlyConfigured:
        return ""
    return _normalize_profile_name(value)


def disabled_package_ids() -> frozenset[str]:
    """被 ``PACKAGE_DISABLE``（及 ``PACKAGE_PROFILE`` 展开）摘除的官方包 id。

    每次读 settings、不缓存：宿主可就地改写 settings，测试也会用
    ``override_settings`` 切换组合，缓存会让两处消费面看到不同的名单。
    Django 未配置时（独立运行的门禁脚本、插件自测）没有装配可言，按「无摘除」返回空集。
    """

    from django.core.exceptions import ImproperlyConfigured

    try:
        value = kernel_setting("PACKAGE_DISABLE")
    except ImproperlyConfigured:
        value = None
    ids = set(_as_tuple(value))
    profile = configured_package_profile()
    if profile:
        ids.update(resolve_package_profile(profile))
    return frozenset(ids)


def is_package_enabled(package_id: str) -> bool:
    """官方包是否在装配中（未列入 ``PACKAGE_DISABLE`` 即视为启用）。"""

    return str(package_id).strip() not in disabled_package_ids()


def disabled_package_of_module(module: str) -> str | None:
    """模块路径（``<pkg>.<sub>``）的根包被摘除时返回该包 id，否则返回 ``None``。"""

    root = str(module).split(".", 1)[0].strip()
    return root if root and root in disabled_package_ids() else None
