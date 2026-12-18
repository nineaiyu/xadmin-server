#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""模块路由声明覆盖守护：URL resolver 全量扫描 → 模块 routes / 内核豁免对账。

模块裁剪的 HTTP 门禁只看 ``ModuleSpec.routes``（``common/core/modules/gate.py``）。
若真实 URL resolver 里存在属于「可按模块裁剪的 app」的路径，却没有任何模块声明
覆盖它，停用对应模块后这些接口仍可进入宿主（典型：``screen-templates``、
``screen-clipboard`` 漏出 ``analysis.routes``）。

本模块把三份事实源放在一起对账：

- 真实路由：``django.urls.get_resolver()`` 全量遍历得到的静态路径前缀；
- 可裁剪模块声明：``all_module_specs()`` 中非 ``core`` 模块的 ``routes``；
- 项目常驻路由：各 app 的内核接口（不可裁剪，按顶层路径段显式登记在
  ``CORE_ROUTE_EXEMPTIONS``，而不是按「app 含 core 模块」整体放行——否则同一 app
  下新增的可裁剪模块接口也会被静默视为内核路由）。

``audit_module_route_coverage()`` 返回未被覆盖的路由列表；测试断言其为空，新增
可裁剪模块的 URL 若忘记写进 ``xadmin.json`` 的 ``routes`` 会被立刻拦下。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from django.apps import apps as django_apps
from django.urls import URLResolver, get_resolver

from .registry import all_module_specs
from .routes import _pattern_source, static_prefix

# 不经过 URL resolver 的框架路由（文档/静态/媒体），与模块裁剪无关。
INFRA_ROUTE_PREFIXES = ("/api-docs/", "/media/", "/api/static/", "/admin/")

# 各 app 中归内核（不可裁剪）的顶层路径段：`/api/<app>/<segment>`。
# 只登记已有内核接口段；新增段若未声明，守卫会报「未覆盖」并要求显式归类。
# 身份/系统/审计 app 同时含内核能力与可裁剪模块，故必须逐段登记，不能整 app 豁免。
CORE_ROUTE_EXEMPTIONS: dict[str, tuple[str, ...]] = {
    "identity": (
        "account-risks",
        "auth",
        "authorized-applications",
        "dept",
        "directory",
        "impersonate",
        "login",
        "login-policies",
        "logout",
        "my-authorized-applications",
        "online",
        "passkeys",
        "personal-access-tokens",
        "posts",
        "refresh",
        "register",
        "role",
        "rules",
        "user",
        "userinfo",
    ),
    "system": (
        "config",
        "configs",
        "credentials",
        "dashboard",
        "dict",
        "field",
        "menu",
        "modules",
        "permission",
        "routes",
        "saved-views",
        "tags",
    ),
    "audit": ("logs", "user"),
    # settings app 仅 ldap 模块的一条路由可裁剪（已由 ldap 模块声明覆盖），其余
    # 站点设置 / 登录安全 / 验证码 / 通知配置属内核常驻能力。
    "settings": (
        "basic",
        "bind",
        "captcha",
        "email",
        "ip",
        "login",
        "mfa",
        "monitor",
        "notify",
        "oauth",
        "password",
        "register",
        "reset",
        "scim",
        "setting",
        "sms",
        "verify",
    ),
}


@dataclass(frozen=True)
class ResolverLeaf:
    """URL resolver 的一条叶子路由（静态前缀）；``app`` 为 None 表示根挂载。"""

    app: str | None
    path: str


def _app_label_of(urlconf: Any) -> str | None:
    """include 目标模块 → 已安装 Django app label（根/匿名 include 返回 None）。"""

    name = getattr(urlconf, "__name__", None)
    if not isinstance(name, str) or "." not in name:
        return None
    first = name.split(".", 1)[0]
    try:
        django_apps.get_app_config(first)
    except LookupError:
        return None
    return first


def _walk(patterns: Any, prefix: str, app: str | None, out: list[ResolverLeaf]) -> None:
    for pattern in patterns:
        fragment = _pattern_source(pattern).strip("^$")
        full = prefix + fragment
        if isinstance(pattern, URLResolver):
            _walk(pattern.url_patterns, full, _app_label_of(pattern.urlconf_module) or app, out)
            continue
        path = static_prefix(full)
        if path:
            out.append(ResolverLeaf(app=app, path=path))


def iter_resolver_leaves() -> tuple[ResolverLeaf, ...]:
    """全量遍历当前 URL resolver，返回叶子静态前缀（去重）。"""

    leaves: list[ResolverLeaf] = []
    _walk(get_resolver().url_patterns, "", None, leaves)
    seen: set[ResolverLeaf] = set()
    ordered = []
    for leaf in leaves:
        if leaf not in seen:
            seen.add(leaf)
            ordered.append(leaf)
    return tuple(ordered)


def module_app_labels(specs: Any = None) -> frozenset[str]:
    """承载可裁剪模块路由的已安装 app label 集合。"""

    installed = {config.label for config in django_apps.get_app_configs()}
    labels: set[str] = set()
    for spec in specs if specs is not None else all_module_specs():
        if spec.level == "core":
            continue
        if spec.owner in installed:
            labels.add(spec.owner)
        for route in spec.routes:
            match = re.match(r"^\^?/api/([a-z0-9_]+)(?:/|$)", route)
            if match and match.group(1) in installed:
                labels.add(match.group(1))
    return frozenset(labels)


def _exempt_by_core_segment(app: str, path: str, exemptions: dict[str, tuple[str, ...]]) -> bool:
    prefix = f"/api/{app}/"
    if not path.startswith(prefix):
        return False
    segment = path[len(prefix) :].split("/", 1)[0]
    return segment in exemptions.get(app, ())


def find_uncovered_routes(
    leaves: Any = None,
    specs: Any = None,
    exemptions: dict[str, tuple[str, ...]] | None = None,
    infra: tuple[str, ...] | None = None,
) -> tuple[ResolverLeaf, ...]:
    """返回未被模块 routes / 内核段豁免 / 基础设施豁免覆盖的叶子路由。"""

    all_leaves = tuple(leaves) if leaves is not None else iter_resolver_leaves()
    all_specs = tuple(specs) if specs is not None else all_module_specs()
    core_exemptions = CORE_ROUTE_EXEMPTIONS if exemptions is None else exemptions
    infra_prefixes = INFRA_ROUTE_PREFIXES if infra is None else infra
    routes = tuple(route for spec in all_specs if spec.level != "core" for route in spec.routes)
    module_apps = module_app_labels(all_specs)

    missing: list[ResolverLeaf] = []
    for leaf in all_leaves:
        if any(re.match(route, leaf.path) for route in routes):
            continue
        if leaf.app is None:
            if leaf.path == "/" or leaf.path.startswith(infra_prefixes):
                continue
            missing.append(leaf)
            continue
        if leaf.app not in module_apps:
            continue
        if _exempt_by_core_segment(leaf.app, leaf.path, core_exemptions):
            continue
        missing.append(leaf)
    return tuple(missing)


def audit_module_route_coverage() -> tuple[ResolverLeaf, ...]:
    """生产守卫入口：返回所有未声明的模块 app 路由（空元组=通过）。"""

    return find_uncovered_routes()
