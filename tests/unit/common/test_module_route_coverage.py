# -*- coding: utf-8 -*-
"""模块路由声明覆盖守护测试：URL resolver 全量扫描 ↔ 模块 routes / 内核豁免对账。

守护目标：属于可裁剪模块 app 的真实路由必须被某个非 core 模块的 ``routes`` 覆盖，
或者显式登记为内核常驻路径段（``CORE_ROUTE_EXEMPTIONS``）。这样新增路由忘记写进
模块清单（如 ``screen-templates`` / ``screen-clipboard`` 漏出 ``analysis.routes``）
会被测试直接拦下，而不是停用模块后接口仍可访问。
"""

import re
from dataclasses import replace

from common.core.modules import OPTIONAL, ModuleSpec, all_module_specs
from common.core.modules.route_coverage import (
    INFRA_ROUTE_PREFIXES,
    ResolverLeaf,
    audit_module_route_coverage,
    find_uncovered_routes,
    iter_resolver_leaves,
    module_app_labels,
)


def _spec(module_id):
    return next(spec for spec in all_module_specs() if spec.id == module_id)


def test_every_module_app_route_is_declared_or_exempt():
    """全量扫描：所有属于可裁剪模块 app 的路由都有归属（模块 routes 或内核豁免）。"""

    missing = audit_module_route_coverage()
    detail = "\n".join(f"  {leaf.app or '<root>'}: {leaf.path}" for leaf in missing)
    assert missing == (), f"以下路由未被任何可裁剪模块 routes 覆盖，也未登记为内核豁免：\n{detail}"


def test_resolver_contains_analysis_screen_template_and_clipboard_routes():
    leaves = {(leaf.app, leaf.path) for leaf in iter_resolver_leaves()}
    assert ("dataset", "/api/dataset/screen-templates") in leaves
    assert ("dataset", "/api/dataset/screen-clipboard") in leaves


def test_analysis_routes_cover_screen_template_and_clipboard_paths():
    analysis = _spec("analysis")
    for path in (
        "/api/dataset/screen-templates",
        "/api/dataset/screen-templates/",
        "/api/dataset/screen-templates/search-columns",
        "/api/dataset/screen-clipboard",
        "/api/dataset/screen-clipboard/search-fields",
    ):
        assert any(re.match(route, path) for route in analysis.routes), f"analysis.routes 未覆盖 {path}"


def test_shared_identity_search_routes_belong_to_search_module():
    search = _spec("search")
    for path in (
        "/api/identity/search/user",
        "/api/identity/search/user/search-columns",
        "/api/identity/search/role",
        "/api/identity/search/dept",
        "/api/identity/search/post",
    ):
        assert any(re.match(route, path) for route in search.routes), f"search.routes 未覆盖 {path}"


def test_missing_declaration_in_module_app_is_reported():
    leaves = (ResolverLeaf("dataset", "/api/dataset/ghost-endpoint"),)
    assert find_uncovered_routes(leaves=leaves) == leaves


def test_missing_shared_search_declaration_is_reported():
    """identity/search 是 search 模块的共享接口；声明缺失必须被报出（不能默认归内核）。"""

    specs = tuple(
        replace(spec, routes=tuple(r for r in spec.routes if r != "^/api/identity/search/"))
        if spec.id == "search"
        else spec
        for spec in all_module_specs()
    )
    leaves = (ResolverLeaf("identity", "/api/identity/search/user"),)
    assert find_uncovered_routes(leaves=leaves, specs=specs) == leaves


def test_core_exemption_is_per_segment_not_per_app():
    assert find_uncovered_routes(leaves=[ResolverLeaf("identity", "/api/identity/user")]) == ()
    new_leaf = (ResolverLeaf("identity", "/api/identity/unregistered-core-endpoint"),)
    assert find_uncovered_routes(leaves=new_leaf) == new_leaf


def test_app_without_trimmable_modules_is_ignored():
    leaves = (ResolverLeaf("file", "/api/file/only-core-route"),)
    assert find_uncovered_routes(leaves=leaves) == ()


def test_root_infra_routes_are_ignored_but_unknown_root_route_is_reported():
    infra = tuple(ResolverLeaf(None, prefix) for prefix in INFRA_ROUTE_PREFIXES)
    assert find_uncovered_routes(leaves=infra) == ()
    ghost = (ResolverLeaf(None, "/api/ghost/"),)
    assert find_uncovered_routes(leaves=ghost) == ghost


def test_module_apps_include_dataset_and_exclude_untrimmable_file():
    labels = module_app_labels()
    assert "dataset" in labels
    assert "file" not in labels


def test_guard_accepts_explicit_custom_specs():
    """纯函数接口可注入测试数据：新模块声明覆盖后即通过。"""

    dataset_leaf = ResolverLeaf("dataset", "/api/dataset/ghost-biz")
    # 已安装 app dataset 的新路由没有任何声明 → 报出
    assert find_uncovered_routes(leaves=[dataset_leaf]) == (dataset_leaf,)
    # 任意非 core 模块声明了同一路径即可覆盖
    ghost_spec = ModuleSpec("ghost_biz", "幽灵业务", OPTIONAL, routes=("^/api/dataset/ghost-biz",))
    specs = (*all_module_specs(), ghost_spec)
    assert find_uncovered_routes(leaves=[dataset_leaf], specs=specs) == ()
