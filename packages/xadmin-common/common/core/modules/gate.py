#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块注册表：禁用模块的路由/菜单/权限点裁剪。"""

import re
from functools import lru_cache
from typing import Any

from django.db.models import Q

import common.contracts as contracts
from common.utils import get_logger

from .registry import _resolve_modules_cached, module_index, resolve_modules
from .specs import MENU_TYPE_DIRECTORY, MENU_TYPE_PERMISSION

logger = get_logger(__name__)


_disabled_specs_cache: tuple[Any, ...] | None = None


def _disabled_specs() -> tuple[Any, ...]:
    """当前停用模块声明（仅缓存成功解析结果；覆盖行读取失败回退基线时不缓存）。"""

    global _disabled_specs_cache
    if _disabled_specs_cache is not None:
        return _disabled_specs_cache
    from . import registry

    resolution = resolve_modules()
    index = module_index()
    specs = tuple(index[mid] for mid in sorted(resolution.disabled))
    if registry._RESOLUTION_CACHE is not None:
        _disabled_specs_cache = specs
    return specs


def _clear_disabled_specs_cache() -> None:
    global _disabled_specs_cache
    _disabled_specs_cache = None


_disabled_specs.cache_clear = _clear_disabled_specs_cache  # type: ignore[attr-defined]


@lru_cache(maxsize=1)
def _disabled_route_pairs() -> tuple[tuple[re.Pattern[str], str], ...]:
    """(编译正则, 模块 id) 对：网关命中后能报出「哪个模块被停用」。"""

    pairs = []
    for spec in _disabled_specs():
        for prefix in spec.routes:
            pairs.append((re.compile(prefix), spec.id))
    return tuple(pairs)


def disabled_route_patterns() -> tuple[Any, ...]:
    """禁用模块的请求路径正则（空元组 = 无裁剪，调用方走零开销旁路）。"""

    return tuple(pattern for pattern, _mid in _disabled_route_pairs())


def match_disabled_module(path: str) -> str:
    """返回命中的停用模块 id（未命中返回空串）；供网关 404 响应携带模块标识。"""

    for pattern, module_id in _disabled_route_pairs():
        if pattern.match(path or ""):
            return module_id
    return ""


@lru_cache(maxsize=1)
def _disabled_ws_regexes() -> tuple[Any, ...]:
    patterns = []
    for spec in _disabled_specs():
        for prefix in spec.ws_routes:
            patterns.append(re.compile(prefix))
    return tuple(patterns)


def disabled_ws_patterns() -> tuple[Any, ...]:
    """禁用模块的 WebSocket 路径正则（空元组 = 无裁剪，调用方走零开销旁路）。"""

    return _disabled_ws_regexes()


def is_ws_path_trimmed(path: str) -> bool:
    """WS 路径（ASGI ``scope["path"]``，含前导斜杠）是否命中停用模块通道。"""

    patterns = _disabled_ws_regexes()
    if not patterns:
        return False
    return any(pattern.match(path or "") for pattern in patterns)


class ModuleTrimWebsocketMiddleware:
    """停用模块的 WebSocket 通道准入（第六层裁剪，fail-closed）。

    与 HTTP 侧 ``ModuleGateMiddleware`` 同源：通道归属在 ``ModuleSpec.ws_routes``
    单点声明，停用模块的通道在认证与 consumer 之前直接拒绝（close 4404，语义=
    通道不存在），避免「页面与 REST 已隐藏、WS 仍可连」的半残状态。

    - 未配置停用模块时零开销直通（不发散任何正则匹配）；
    - 内核通道（``ws/message``、``ws/tasks/log``）不声明即不拦截。
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> Any:
        if scope.get("type") == "websocket" and is_ws_path_trimmed(scope.get("path", "")):
            logger.warning("websocket rejected by module trim: %s", scope.get("path"))
            await send({"type": "websocket.close", "code": 4404})
            return
        return await self.app(scope, receive, send)


def permission_prefixes_of(specs: Any) -> tuple[Any, ...]:
    """给定模块集合的权限点 path 前缀。

    两条来源合并：
    1. ``ModuleSpec.permissions``：菜单树覆盖不到的权限点（如全局搜索）；
    2. ``ModuleSpec.routes``：路由前缀去掉 ``^`` 与前导 ``/`` 后的形态
       （权限点 path 形如 ``api/chat/room$``），保证权限码隐藏不依赖菜单层级
       ——管理员把权限点挂到别的菜单下也不会漏。
    """

    prefixes = []
    for spec in specs:
        prefixes.extend(spec.permissions)
        for route in spec.routes:
            path = route.lstrip("^").lstrip("/")
            if path:
                prefixes.append(path)
    return tuple(prefixes)


def disabled_permission_prefixes() -> tuple[Any, ...]:
    """当前停用模块的权限点 path 前缀。"""

    return permission_prefixes_of(_disabled_specs())


_disabled_menu_pks_cache: frozenset[Any] | None = None


def _menu_rows_for_filter() -> list[Any]:
    """读取菜单过滤所需的最小行快照（属性访问式契约引用，把模型加载推迟到调用期）。"""

    return list(contracts.Menu.objects.values_list("pk", "parent_id", "menu_type", "name", "path"))


def _disabled_menu_pks_uncached() -> frozenset[Any]:
    """停用模块需隐藏的菜单主键；读取失败向上抛出（调用方 fail-closed，且失败不缓存）。"""

    global _disabled_menu_pks_cache
    if _disabled_menu_pks_cache is not None:
        return _disabled_menu_pks_cache
    if not _disabled_specs():
        _disabled_menu_pks_cache = frozenset()
        return _disabled_menu_pks_cache
    try:
        # 属性访问式契约引用：本模块在 settings 加载期被 config 消费（早于应用注册表就绪），
        # from-import 会在导入期触发模型加载；经模块命名空间访问把加载推迟到调用期
        rows = _menu_rows_for_filter()
    except Exception as exc:  # noqa: BLE001 菜单过滤读取失败必须 fail-closed，且不缓存失败
        logger.warning("module menu filter read failed (fail-closed, retry next request): %s", exc)
        raise

    # 整包摘除时被摘包种子不装载（其叶子行不在库中），平台占位目录在库里没有子行可判；
    # 传 prune_empty_dirs 让「空目录」同样按空分组隐藏（仅配置了包级摘除时生效）
    hidden = compute_hidden_menu_pks(rows, prune_empty_dirs=bool(resolve_modules().package_disabled))
    if hidden:
        logger.info("module menu filter: %s menus hidden", len(hidden))
    _disabled_menu_pks_cache = hidden
    return hidden


def _clear_disabled_menu_pks_cache() -> None:
    global _disabled_menu_pks_cache
    _disabled_menu_pks_cache = None


_disabled_menu_pks_uncached.cache_clear = _clear_disabled_menu_pks_cache  # type: ignore[attr-defined]


def _disabled_menu_pks() -> frozenset[Any]:
    return _disabled_menu_pks_uncached()


def compute_hidden_menu_pks(
    rows: Any, names: Any = None, prefixes: Any = None, *, prune_empty_dirs: bool = False
) -> frozenset[Any]:
    """计算需隐藏的菜单主键（纯函数：运行期过滤与种子导入共用同一口径）。

    规则：

    1. ``names`` 指定的菜单根 → 其整棵子树（含权限点行）；
    2. 权限点行 ``path`` 命中 ``prefixes`` → 该行本身（不依赖菜单层级，防止被改挂）；
    3. 子节点被全部隐藏的目录 → 目录本身（避免前端出现空分组）；``prune_empty_dirs=True``
       时（整包摘除：被摘包种子未装载，其平台占位目录在库里没有子行）本就无子行的空目录
       同样隐藏。

    :param rows: 可迭代的 ``(pk, parent_id, menu_type, name, path)``
    :param names: 需隐藏的菜单根 name（默认取停用模块声明）
    :param prefixes: 需隐藏的权限点 path 前缀（默认取停用模块声明）
    :param prune_empty_dirs: 是否把无子行的空目录也按空分组隐藏（包级摘除场景）
    """

    names = {name for spec in _disabled_specs() for name in spec.menus} if names is None else set(names)
    prefixes = disabled_permission_prefixes() if prefixes is None else tuple(prefixes)
    if not names and not prefixes:
        return frozenset()

    # 入参可能是生成器（种子侧直接传推导式），必须物化：rows 会被遍历两次
    rows = list(rows)
    children: dict[str, Any] = {}
    by_name: dict[str, Any] = {}
    hidden: set[Any] = set()
    # _prefix_regex 返回的是给 path__regex 用的模式串，这里需要编译后再自行匹配
    permission_re = re.compile(_prefix_regex(prefixes)) if prefixes else None
    for pk, parent_id, menu_type, name, path in rows:
        children.setdefault(parent_id, []).append(pk)
        by_name.setdefault(name, []).append(pk)
        if permission_re is not None and menu_type == MENU_TYPE_PERMISSION and path and permission_re.match(path):
            hidden.add(pk)

    hidden.update(pk for name in names for pk in by_name.get(name, ()))
    stack = list(hidden)
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in hidden:
                hidden.add(child)
                stack.append(child)

    directories = [(pk, parent_id) for pk, parent_id, menu_type, _n, _p in rows if menu_type == MENU_TYPE_DIRECTORY]
    changed = True
    while changed:
        changed = False
        for pk, _parent_id in directories:
            if pk in hidden:
                continue
            kids = children.get(pk) or []
            if (kids or prune_empty_dirs) and all(child in hidden for child in kids):
                hidden.add(pk)
                changed = True
    return frozenset(hidden)


def filter_menu_queryset(queryset: Any) -> Any:
    """剔除禁用模块的菜单行（含权限点行）；无禁用模块时原样返回。

    读取或查询异常一律 fail-closed（返回空集，宁可少显示也不泄露停用模块菜单），
    且失败结果不缓存，下次请求重试。
    """

    resolution = resolve_modules()
    if resolution.is_full:
        return queryset
    try:
        hidden = _disabled_menu_pks()
        prefixes = disabled_permission_prefixes()
        if not hidden and not prefixes:
            return queryset
        conditions = []
        if hidden:
            conditions.append(Q(pk__in=tuple(hidden)))
        if prefixes:
            conditions.append(Q(menu_type=contracts.Menu.MenuChoices.PERMISSION, path__regex=_prefix_regex(prefixes)))
        condition = conditions[0]
        for extra in conditions[1:]:
            condition |= extra
        return queryset.exclude(condition)
    except Exception as exc:  # noqa: BLE001 依赖异常时 fail-closed（宁可少显示，不泄露停用模块菜单）
        logger.error("module menu filter failed, hide permission menus: %s", exc)
        return queryset.none()


@lru_cache(maxsize=8)
def _prefix_regex(prefixes: tuple[Any, ...]) -> str:
    """停用模块前缀正则：后缀必须是段边界（``/``、权限点结尾 ``$`` 或字符串结尾）。

    无边界时 ``api/dataset/datasets`` 会误伤 ``api/dataset/datasets-v2``（过度隐藏）。
    """
    normalized = sorted({str(prefix).lstrip("^").lstrip("/").rstrip("/") for prefix in prefixes if str(prefix)})
    return "^(" + "|".join(re.escape(prefix) + r"(/|\$|$)" for prefix in normalized) + ")"


def invalidate_trimmed_caches(resolution: Any = None) -> int:
    """清理受模块裁剪影响的缓存（进程内首次模块解析时调用一次）。

    菜单路由与用户权限码缓存 TTL 均为 24 小时，而模块组合只在配置变更并重启后生效：
    进程内清理一次，避免「模块已关停、菜单仍显示 24 小时」。未配置停用模块
    （preset=full 且无覆盖）时直接返回 0，无任何开销。

    ``resolution`` 由调用方显式传入以避免重复解析（registry 首次解析时传入）；
    省略时直接取缓存解析结果——不经过 ``resolve_modules()``，否则会触发
    registry 的一次性自动清理，把本次要清理的缓存提前删掉。
    """

    if resolution is None:
        resolution = _resolve_modules_cached()
    if resolution.is_full:
        return 0
    from django.core.cache import cache

    removed = 0
    for pattern in (
        "magic_cache_data_get_user_permission*",
        "magic_cache_response_UserRoutesAPIView*",
        "metadata_payload_*",
    ):
        try:
            removed += cache.delete_pattern(pattern) or 0
        except Exception as exc:  # noqa: BLE001 缓存异常不影响启动
            logger.warning("module trim invalidate %s failed: %s", pattern, exc)
    logger.info("module trim: invalidated %s cached entries", removed)
    return removed
