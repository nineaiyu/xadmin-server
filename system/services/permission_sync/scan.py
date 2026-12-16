#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""菜单权限点同步内核：路由扫描与缺口规划。"""

import re
from collections import Counter
from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string

from common.core.url_inventory import get_all_url_dict, get_doc_first_line, permission_path_matches
from common.utils import get_logger
from system.models import Menu, ModelLabelField
from system.utils.platform.menu import MENU_TITLE_MAX, _truncate_title, get_view_permissions

from .constants import DEAD_ENDPOINT_PREFIXES
from .declarations import (
    PARENT_MENU_MAP,
    RUNTIME_PERMISSION_PREFIXES,
    SHARED_METHOD_PATHS,
    SKIP_ROUTE_PREFIXES,
)
from .types import PERMISSION_MENU_RANK_BASE, PlanItem, RouteInfo

logger = get_logger(__name__)


def sample_path(path: str) -> str:
    """把 URL 正则样例化为可 resolve 的请求路径（与权限判定脚本同口径）。"""
    s = path.replace("[^/.]+", "1").replace("[^/]+", "1").replace("\\d+", "1").replace(".*", "x")
    s = re.sub(r"\(\?P<[^>]+>", "", s)
    return s.replace("(?:", "").replace(")", "").replace("?", "")


def url_to_sample(url: str) -> str:
    return sample_path("/" + url.rstrip("$"))


def path_whitelisted(sample: str, method: str) -> bool:
    return any(
        re.match(w_url, sample) and ("*" in methods or method in methods)
        for w_url, methods in settings.PERMISSION_WHITE_URL.items()
    )


def permission_face(view_cls: Any) -> str:
    """视图的权限面三分类：menu（菜单权限链）/ public（显式公开）/ custom（自定义权限类）。

    - menu：未声明 permission_classes（走 ViewSet 默认链）或 IsAuthenticated 链；
    - public：显式 AllowAny 或空清单（认证前 / 面向匿名，无需权限点）；
    - custom：其余（PatScopePermission 等自管权限类）——既不走菜单链也不公开，
      此前被扫描静默跳过：未登记权限点时非超管恒 403 且无任何告警。
    """
    permission_classes = getattr(view_cls, "permission_classes", None)
    if permission_classes is None:
        return "menu"
    names = [getattr(item, "__name__", "") for item in permission_classes]
    if not permission_classes or "AllowAny" in names:
        return "public"
    if "IsAuthenticated" in names:
        return "menu"
    return "custom"


def requires_permission(view_cls: Any) -> bool:
    """视图是否走默认菜单权限链（menu 权限面；public / custom 不走）。"""
    return permission_face(view_cls) == "menu"


def unclassified_views(routes: Any) -> list[str]:
    """custom 权限面且未登记豁免的视图路径（排序去重）。

    豁免清单见 ``declarations.PERMISSION_EXEMPT_VIEWS``（逐条注明自管原因）；
    新增 custom 视图必须显式登记豁免或改为标准权限链——这就是
    「无显式权限点即失败」的收口点：不再静默不可见。
    """
    from .declarations import PERMISSION_EXEMPT_VIEWS

    seen = set()
    for route in routes:
        if getattr(route, "permission_face", "") != "custom":
            continue
        if route.view in PERMISSION_EXEMPT_VIEWS or route.view in seen:
            continue
        seen.add(route.view)
    return sorted(seen)


def ensure_urlconf_loaded() -> None:
    """确保 URLconf 模块已导入（get_all_url_dict 内部走 import_string(ROOT_URLCONF)，
    命令行/测试进程未加载 URLconf 时会 ImportError）。"""
    from django.utils.module_loading import import_module

    import_module(settings.ROOT_URLCONF)


def build_route_index() -> Any:
    """扫描全量路由（仅 api/ 前缀），解析出视图、方法与是否需要权限点。"""
    from django.urls import resolve
    from django.urls.exceptions import Resolver404

    ensure_urlconf_loaded()

    routes = []
    for item in get_all_url_dict(""):
        url = str(item.get("url") or "")
        if not url.startswith("api/"):
            continue
        if url.startswith(SKIP_ROUTE_PREFIXES):
            continue
        sample = url_to_sample(url)
        resolved = None
        for candidate in (sample, f"{sample}/"):
            try:
                resolved = resolve(candidate)
                break
            except Resolver404:
                continue
        if resolved is None:
            logger.warning(f"route resolve failed, skip: {url}")
            continue
        routes.append(
            RouteInfo(
                view=str(item.get("view")),
                name=str(item.get("name")),
                url=url,
                sample=sample,
                actions=dict(getattr(resolved.func, "actions", {}) or {}),
                view_cls=getattr(resolved.func, "cls", None),
                requires_permission=requires_permission(getattr(resolved.func, "cls", None)),
                permission_face=permission_face(getattr(resolved.func, "cls", None)),
            )
        )
    return routes


def load_permission_menus() -> Any:
    """加载参与同步/审计的权限点菜单（遵循功能模块裁剪）。

    停用模块的路由不会装配，其权限点若仍参与孤儿判定，``--prune`` 会把它们
    当成「已下线权限点」物理删除。这里复用运行期同一套裁剪过滤，保证
    「模块停用后权限点只是隐藏，不会被清理」。
    """
    from common.core.modules.gate import filter_menu_queryset

    queryset = Menu.objects.filter(menu_type=Menu.MenuChoices.PERMISSION, deleted_at__isnull=True)
    return list(filter_menu_queryset(queryset).select_related("meta"))


def _method_covers(perm: Any, path: Any, method: Any) -> Any:
    """方法匹配：同方法直接命中；登记的多方法共享端点按 SHARED_METHOD_PATHS 放宽。"""
    perm_method = (perm.method or "").upper()
    if perm_method == method:
        return True
    shared = SHARED_METHOD_PATHS.get(f"{path}$") or ()
    return method in shared and perm_method in shared


def find_covering(perms: Any, path: Any, method: Any) -> Any:
    """与运行时 get_menu_pk 同口径：精确 `path$` 优先，其次段边界前缀回退。

    回退匹配复用 ``common.core.url_inventory.permission_path_matches``（单点口径），
    无 `$` 的 `api/user` 不粘连命中 `/api/userfoo`——扫描器口径比运行时宽
    会产生「已覆盖」的漏报。
    """
    exact = f"{path}$"
    for perm in perms:
        if perm.path == exact and _method_covers(perm, path, method):
            return perm
    target = "/" + path
    for perm in perms:
        if not _method_covers(perm, path, method):
            continue
        if permission_path_matches(perm.path, target):
            return perm
    return None


def _shared_list_parent_covers(perms: Any, path: Any, method: Any) -> bool:
    """共享 list 子 action 的运行时口径：剥掉已登记后缀后按父级 list 权限解析。

    这类端点（如数据集 ``datasets/meta``）在运行时由 ``IsAuthenticated`` 剥后缀命中
    父级 ``list`` 权限点，不需要独立权限点；扫描器必须同口径，否则种子会被误导去
    登记一个运行期永不命中的权限码。
    """
    from common.core import permission_meta

    pattern = permission_meta.shared_list_pattern()
    if pattern is None:
        return False
    url = "/" + str(path).lstrip("/")
    stripped = pattern.sub("", url, count=1)
    if stripped == url:
        return False
    return find_covering(perms, stripped.lstrip("/").rstrip("/"), method) is not None


def scan_gaps(routes: Any, perms: Any) -> Any:
    """扫描需要权限点但未覆盖的端点：返回 [(RouteInfo, METHOD, action)]。"""
    gaps = []
    for route in routes:
        if not route.requires_permission or route.url.startswith(DEAD_ENDPOINT_PREFIXES):
            continue
        path = route.url.rstrip("$")
        for method, action in route.actions.items():
            upper = method.upper()
            if upper == "PUT":  # 生成器设计：ViewSet 忽略 PUT（前端统一用 PATCH）
                continue
            if upper == "HEAD":
                # DRF 在请求链路中给带 get 的路由自动补 head→get（rest_framework/viewsets.py），
                # 与 GET 同 handler、不需要独立权限点；跳过可避免「进程已服务过请求」时的虚报
                continue
            if path_whitelisted(route.sample, upper):
                continue
            if find_covering(perms, path, upper):
                continue
            if _shared_list_parent_covers(perms, path, upper):
                continue
            gaps.append((route, upper, action))
    return gaps


def scan_permission_gaps() -> Any:
    """便捷入口：扫描「代码路由 ↔ 库内权限点」缺口（doctor / 启动自检 / post_upgrade 共用）。

    返回 ``[(RouteInfo, METHOD, action)]``；空列表表示当前库的权限点已完整覆盖。
    注意：读库（``Menu`` 表），空库场景应先执行初始化。
    """
    return scan_gaps(build_route_index(), load_permission_menus())


def mapped_parent_menus() -> dict[str, Any]:
    """``PARENT_MENU_MAP`` 里出现的父菜单名 → 菜单行（一次查全，供缺口解析复用）。

    缺口报告按视图逐个解析父菜单，逐次查库会把同一次报告放大成「缺口视图数」条
    同形查询；映射表规模固定，预先取回即可。
    """
    names = {target if isinstance(target, str) else target[1] for target in PARENT_MENU_MAP.values()}
    if not names:
        return {}
    rows = Menu.objects.filter(name__in=names, menu_type=Menu.MenuChoices.MENU, deleted_at__isnull=True)
    return {menu.name: menu for menu in rows}


def resolve_view_context(
    view: Any, view_route_urls: Any, perms: Any, default_parent: Any = None, mapped_parents: Any = None
) -> Any:
    """解析某视图的权限码后缀与父菜单（返回 (suffix, parent, source)）。

    优先复用同视图既有权限点（后缀/父菜单），保证与 UI 生成结果一致；
    无同源权限点时按 PARENT_MENU_MAP 前缀映射，最后回退 default_parent。

    ``mapped_parents`` 传入 :func:`mapped_parent_menus` 的结果可省掉逐视图查库
    （批量解析场景）；缺省保持逐次查询的原语义。
    """
    suffixes, parents = [], []
    for perm in perms:
        if perm.path not in view_route_urls and f"{perm.path}$" not in view_route_urls:
            continue
        if ":" in perm.name:
            suffixes.append(perm.name.split(":", 1)[1])
        if perm.parent_id:
            parents.append(perm.parent)
    if suffixes:
        suffix = Counter(suffixes).most_common(1)[0][0]
        parent = Counter(parents).most_common(1)[0][0] if parents else None
        return suffix, parent, "existing"

    for prefix, target in PARENT_MENU_MAP.items():
        if not any(url.startswith(prefix) for url in view_route_urls):
            continue
        # 兼容两种声明：字符串 = 权限码后缀与父菜单同名；元组 = (后缀, 父菜单 name)
        suffix, menu_name = target if isinstance(target, tuple) else (target, target)
        if mapped_parents is not None:
            parent = mapped_parents.get(menu_name)
        else:
            parent = Menu.objects.filter(
                name=menu_name, menu_type=Menu.MenuChoices.MENU, deleted_at__isnull=True
            ).first()
        if parent:
            return suffix, parent, "prefix-map"

    if default_parent:
        return default_parent.name, default_parent, "default"
    return None, None, "unresolved"


def build_plans(gaps: Any, routes: Any, perms: Any, default_parent: Any = None) -> Any:
    """把缺口规划为待创建的权限点（不落库）。返回 (plans, unresolved)。"""
    by_view: dict[str, list[Any]] = {}
    for route, method, action in gaps:
        by_view.setdefault(route.view, []).append((route, method, action))

    ensure_urlconf_loaded()
    plans, unresolved = [], []
    for view, items in sorted(by_view.items()):
        all_urls = {r.url for r in routes if r.view == view}
        suffix, parent, source = resolve_view_context(view, all_urls, perms, default_parent)
        if not suffix:
            unresolved.extend(items)
            continue

        canonical = {}
        for entry in get_view_permissions(view, suffix):
            canonical[(entry["url"], str(entry["method"]).upper())] = entry

        for index, (route, method, action) in enumerate(sorted(items, key=lambda x: (x[0].url, x[1]))):
            entry = canonical.get((route.url, method))
            if entry:
                code = entry["code"]
                description = entry["description"] or view
                labels = list(entry.get("models") or [])
                plan_source = "generator"
            else:
                # 兜底：与 get_view_permissions 同规则的 code（视图未产出该路由时）
                code_part = action.title().replace("_", "").replace("-", "")
                code = f"{code_part[0].lower()}{code_part[1:]}:{suffix}"
                description = view
                labels = []
                plan_source = "fallback"

            model_pks = list(
                ModelLabelField.objects.filter(
                    field_type=ModelLabelField.FieldChoices.ROLE, parent=None, name__in=labels
                ).values_list("pk", flat=True)
            )
            plans.append(
                PlanItem(
                    view=view,
                    url=route.url,
                    method=method,
                    action=action,
                    code=code,
                    description=description,
                    parent_id=parent.pk if parent else None,
                    parent_name=parent.name if parent else "",
                    model_pks=model_pks,
                    rank=PERMISSION_MENU_RANK_BASE + index,
                    source=plan_source,
                )
            )
    return plans, unresolved


def refresh_titles(routes: Any, perms: Any = None, *, dry_run: bool = False) -> Any:
    """只修超限标题（>24 字或带句号/省略号），短标题视为人工收敛不改。

    生成器只负责新增权限点；docstring 首行口径变化（例如长句拆成「短标题 +
    详细段落」）后，存量 ``MenuMeta.title`` 不会自动跟随。本函数按
    ``(path, method)`` 找回路由，复用与新建同一套 ``get_view_permissions`` 口径
    重算标题；只有与生成器口径不一致**且**超限（或带句号/省略号形态）的标题才更新。

    跳过：运行时模块权限点、i18n key 形式（``menus.*``）的标题——前者由模块
    自身维护，后者是人工维护的翻译键；≤24 字且无句号的短标题可能是管理员在
    菜单页人工收敛过的，不能按生成器口径全量覆盖。
    返回 ``[(menu, old_title, new_title), ...]``。
    """
    perms = perms if perms is not None else load_permission_menus()
    route_by_path = {}
    for route in routes:
        route_by_path[route.url] = route
        route_by_path[route.url.rstrip("$")] = route

    canonical_cache: dict[tuple[str, str], dict[tuple[str, str], Any]] = {}
    changed = []
    for perm in perms:
        if str(perm.pk).startswith(RUNTIME_PERMISSION_PREFIXES):
            continue
        route = route_by_path.get(perm.path) or route_by_path.get(f"{perm.path}$")
        if route is None:
            continue
        method = (perm.method or "").upper()
        if not (route.actions or {}).get(method.lower()):
            continue
        suffix = perm.name.split(":", 1)[1] if ":" in perm.name else ""
        cache_key = (route.view, suffix)
        if cache_key not in canonical_cache:
            canonical_cache[cache_key] = {
                (entry["url"], str(entry["method"]).upper()): entry
                for entry in get_view_permissions(route.view, suffix)
            }
        entry = canonical_cache[cache_key].get((route.url, method))
        # 兜底标题用视图类名（与 get_view_permissions 的回落口径一致），
        # 不写完整模块路径：`system.views.admin.menu.MenuViewSet` 会突破 24 字上限，
        # 一旦落库被固化，菜单树与授权选择器排版会被撑破
        fallback_title = route.view.rsplit(".", 1)[-1]
        if entry is not None:
            new_title = entry["description"] or fallback_title
        else:
            # 普通 ViewSet（非 GenericViewSet）的 action 不在 get_view_permissions
            # 的映射面内：按与生成器相同的回落顺序（action 首行 → 视图首行）取值。
            try:
                view_cls = import_string(route.view)
            except Exception:  # noqa: BLE001 视图导入失败（含可选依赖缺失）时跳过该路由
                continue
            handler = (route.actions or {}).get(method.lower())
            action = getattr(view_cls, handler, None) if handler else None
            # action 缺失时不能取 None.__doc__（"The type of the None singleton." 会被写成标题）
            action_doc = get_doc_first_line(action.__doc__) if action is not None else ""
            new_title = _truncate_title(action_doc or get_doc_first_line(view_cls.__doc__) or fallback_title)
        meta = perm.meta
        if meta is None or not meta.title or meta.title.startswith("menus."):
            continue
        # 只修超限标题（含历史句号/省略号形态）：短标题可能是管理员在菜单页
        # 人工收敛过的，不能按生成器口径全量覆盖。
        if len(meta.title) <= MENU_TITLE_MAX and not meta.title.endswith(("。", "…")):
            continue
        if new_title == meta.title:
            continue
        changed.append((perm, meta.title, new_title))
        if not dry_run:
            meta.title = new_title
            meta.save(update_fields=["title", "updated_time"])
    return changed
