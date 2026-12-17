#!/usr/bin/env python
# -*- coding: utf-8 -*-
# project : xadmin-server
# filename : routes
# author : ly_13
# date : 4/21/2024
import hashlib
import json
from collections.abc import Mapping
from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework.generics import GenericAPIView

from common.base.crypto import format_menu_data, menu_list_to_tree
from common.core.modelset import CacheDetailResponseMixin
from common.core.modules import filter_menu_queryset
from common.core.permission import get_user_menu_queryset
from common.core.response import ApiResponse
from common.decorators import cache_response
from common.utils import get_logger
from system.models import Menu
from system.serializers.route import RouteSerializer

logger = get_logger(__name__)

#: 动态菜单节点最大嵌套深度（防止提供方返回环状 / 过深结构）
MENU_NODE_MAX_DEPTH = 8


def _normalize_menu_node(raw: Any, depth: int = 0) -> dict[str, Any] | None:
    """校验并规整扩展点返回的菜单树节点（结构非法返回 None，由调用方跳过）。"""
    if depth > MENU_NODE_MAX_DEPTH or not isinstance(raw, Mapping):
        return None
    path, meta = raw.get("path"), raw.get("meta")
    if not isinstance(path, str) or not path or not isinstance(meta, Mapping):
        return None
    node = dict(raw)
    name = str(raw.get("name") or path)
    node["name"] = name
    node["pk"] = str(raw.get("pk") or name)
    node["path"] = path
    node["meta"] = dict(meta)
    node["component"] = str(raw.get("component") or "LAYOUT")
    node.setdefault("parent", None)
    children = raw.get("children")
    if children is not None:
        if not isinstance(children, (list, tuple)):
            return None
        normalized_children: list[dict[str, Any]] = []
        for child in children:
            normalized = _normalize_menu_node(child, depth + 1)
            if normalized is None:
                return None
            normalized_children.append(normalized)
        node["children"] = normalized_children
        node["count"] = len(normalized_children)
    return node


def _extension_menu_nodes(user: Any) -> list[dict[str, Any]]:
    """调用 ``core.menu.provider`` 扩展点收集动态菜单节点（异常隔离，不影响种子菜单）。"""
    from common.core.plugin.hub import get_extension_hub
    from common.core.plugin.standard_points import MENU_PROVIDER_POINT

    try:
        report = get_extension_hub().call(MENU_PROVIDER_POINT, user, context={"user": user})
    except Exception:  # noqa: BLE001 扩展点不可用（如注册表被清空）时降级为种子菜单
        logger.warning("动态菜单扩展点调用失败，已降级为种子菜单", exc_info=True)
        return []
    nodes: list[dict[str, Any]] = []
    for result in report.results:
        try:
            candidates = [result] if isinstance(result, Mapping) else list(result)
        except Exception:  # noqa: BLE001 提供方返回不可迭代对象按非法结果跳过
            logger.warning("动态菜单提供方返回结果不可迭代，已跳过", exc_info=True)
            continue
        for raw in candidates:
            node = _normalize_menu_node(raw)
            if node is None:
                logger.warning("动态菜单提供方返回节点结构非法，已跳过")
                continue
            nodes.append(node)
    return nodes


def get_auths(user: Any) -> Any:
    if user.is_superuser:
        menu_obj = filter_menu_queryset(Menu.objects.filter(is_active=True))
    else:
        menu_obj = get_user_menu_queryset(user)
    if not menu_obj:
        menu_obj = Menu.objects.none()
    return menu_obj.filter(menu_type=Menu.MenuChoices.PERMISSION).values_list("name", flat=True).distinct()


def _menu_extension_revision() -> int:
    """菜单扩展点内容修订号（贡献注册 / 卸载后变化，供路由缓存键失效）。"""
    from common.core.plugin.hub import get_extension_hub

    return get_extension_hub().registry.revision


def get_routes_version(data: Any, auths: Any) -> str:
    """路由 + 按钮授权快照的内容指纹：任一菜单/授权变化即变化。

    前端对本地路由快照（CachingAsyncRoutes）按此字段失效——在缓存函数内计算，
    版本与载荷随同一份缓存整体翻转，保证「版本变了 ⇒ 内容也变了」。
    """
    payload = json.dumps([data, list(auths)], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


class UserRoutesAPIView(GenericAPIView, CacheDetailResponseMixin):
    """获取菜单路由"""

    def get_cache_key(self, view_instance: Any, view_method: Any, request: Any, args: Any, kwargs: Any) -> str:
        """路由缓存键 = 用户维度键 + 菜单扩展点修订号（贡献注册 / 卸载后自动换键刷新）。"""
        base_key = super().get_cache_key(view_instance, view_method, request, args, kwargs)
        return f"{base_key}_{_menu_extension_revision()}"

    @extend_schema(exclude=True)
    @cache_response(timeout=3600 * 24, key_func="get_cache_key")
    def get(self, request: Any) -> Any:
        route_list = []
        user_obj = request.user
        menu_type = [Menu.MenuChoices.DIRECTORY, Menu.MenuChoices.MENU]
        if user_obj.is_superuser:
            # 嵌套 meta（OneToOne）预取，缓存失效时不再每菜单一查；
            # rank 并列时以 pk 打破平局：order_by("rank") 单键排序下并列行
            # 的返回顺序由执行计划决定（实测种子数据 system 与 DemoBook 同为
            # rank=1，侧栏顶级菜单顺序跨会话漂移，视觉基线随之抖动）
            route_list = RouteSerializer(
                filter_menu_queryset(Menu.objects.filter(is_active=True, menu_type__in=menu_type))
                .select_related("meta")
                .order_by("rank", "pk"),
                many=True,
                ignore_field_permission=True,
            ).data
        else:
            menu_queryset = get_user_menu_queryset(user_obj)
            if menu_queryset:
                route_list = RouteSerializer(
                    menu_queryset.filter(menu_type__in=menu_type)
                    .select_related("meta")
                    .distinct()
                    .order_by("rank", "pk"),
                    many=True,
                    ignore_field_permission=True,
                ).data

        auths = get_auths(user_obj)
        tree = menu_list_to_tree(route_list)
        dynamic_nodes = _extension_menu_nodes(user_obj)
        if dynamic_nodes:
            tree = [*tree, *dynamic_nodes]
        version_data = [*route_list, *dynamic_nodes] if dynamic_nodes else route_list
        return ApiResponse(
            data=format_menu_data(tree),
            auths=auths,
            version=get_routes_version(version_data, auths),
        )
