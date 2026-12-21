#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件市场 HTTP 管理端点（``/api/xadmin/plugin-market/*``）.

路由（无尾斜杠，SimpleRouter）：
- ``GET  /api/xadmin/plugin-market/catalog`` 目录聚合；
- ``GET  /api/xadmin/plugin-market/updates`` 已装插件更新检测；
- ``POST /api/xadmin/plugin-market/install`` / ``upgrade`` 在线安装 / 升级；
- ``GET  /api/xadmin/plugin-market/plugins/<package_id>`` 插件详情；
- ``POST /api/xadmin/plugin-market/plugins/<package_id>/reviews`` 提交评价；
- ``GET/POST /api/xadmin/plugin-market/sources`` 源列表 / 新增；
- ``PATCH/DELETE /api/xadmin/plugin-market/sources/<pk>`` 修改 / 删除；
- ``POST /api/xadmin/plugin-market/sources/<pk>/refresh|test`` 刷新 / 测试连接；
- ``GET /api/xadmin/plugin-market/reviews`` / ``PATCH .../reviews/<pk>`` 评价列表 / 审核。

鉴权：走项目默认 DRF 权限链（IsAuthenticated + 菜单权限点），权限行由
``plugin_market/seeds/menu.json`` 维护（``plugin_market`` 模块停用时 404）。
统一响应信封：成功 ``ApiResponse(data=payload)``；业务失败 ``code=1001`` +
``detail`` + ``data={ok:False, error, problems}``，HTTP 状态 301→404 / 407、409→409 / 其余 400。
"""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from common.core.response import ApiResponse
from common.core.throttle import FailOpenThrottleMixin
from common.swagger.utils import get_default_response_schema
from plugin_market.services.catalog import list_catalog
from plugin_market.services.catalog_detail import compute_updates, get_plugin_detail
from plugin_market.services.catalog_refresh import refresh_source, test_source
from plugin_market.services.errors import CODE_INDEX_INVALID, CODE_SOURCE_CONFIG, PluginMarketError
from plugin_market.services.installer import install_from_catalog, upgrade_from_catalog
from plugin_market.services.reviews import list_reviews, moderate_review, upsert_review
from plugin_market.services.source_serialize import serialize_source
from plugin_market.services.sources import (
    create_source,
    delete_source,
    get_source,
    list_sources,
    update_source,
)

__all__ = [
    "PluginMarketPluginViewSet",
    "PluginMarketReviewViewSet",
    "PluginMarketSourceViewSet",
    "PluginMarketViewSet",
]

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


class PluginMarketReviewThrottle(FailOpenThrottleMixin, UserRateThrottle):
    """评价提交限流：按登录用户 30 次/分钟（缓存故障 fail-open，不阻断业务）。"""

    scope = "plugin_market_review"
    rate = "30/m"


def _failure_codes(payload: dict[str, Any]) -> set[str]:
    return {str(item.get("code") or "") for item in payload.get("problems") or [] if isinstance(item, dict)}


def _failure_status(payload: dict[str, Any]) -> int:
    """问题码 → HTTP 状态：未找到 404、冲突 / 写入失败 409，其余按请求失败 400。"""

    codes = _failure_codes(payload)
    if "XADM-PKG-301" in codes:
        return 404
    if codes & {"XADM-PKG-407", "XADM-PKG-409"}:
        return 409
    return 400


def _failure_detail(payload: dict[str, Any]) -> str:
    error = str(payload.get("error") or "").strip()
    if error:
        return error
    for item in payload.get("problems") or []:
        if isinstance(item, dict) and item.get("message"):
            return str(item["message"])
    return str(_("Operation failed"))


def _operation_response(payload: dict[str, Any]) -> Response:
    if payload.get("ok"):
        return ApiResponse(data=payload)
    return ApiResponse(
        code=1001,
        detail=_failure_detail(payload),
        data=payload,
        status=_failure_status(payload),
    )


def _error_response(error: PluginMarketError, *, status: int | None = None) -> Response:
    payload = {"ok": False, "error": error.message, "problems": [error.to_problem()]}
    return ApiResponse(
        code=1001,
        detail=error.message,
        data=payload,
        status=status if status is not None else _failure_status(payload),
    )


def _optional_bool(value: Any, field: str) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise PluginMarketError(CODE_INDEX_INVALID, f"{field} 必须是布尔值")


def _body_bool(value: Any, field: str, *, default: bool = False) -> bool:
    parsed = _optional_bool(value, field)
    return default if parsed is None else parsed


class PluginMarketViewSet(viewsets.ViewSet):
    """插件市场

    多源插件目录聚合、更新检测与在线安装 / 升级。
    """

    @extend_schema(responses=get_default_response_schema())
    @action(detail=False, methods=["get"], url_path="catalog")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def catalog(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件市场目录

        聚合多源目录条目与官方内置包，支持 ``q`` 搜索、源 / 分类 / 安装态 / 可更新筛选、
        排序（relevance / name / updated / rating）与分页（page_size 上限 100）。
        """
        params = request.query_params
        try:
            payload = list_catalog(
                q=str(params.get("q") or ""),
                source_id=params.get("source_id"),
                category=str(params.get("category") or ""),
                origin=str(params.get("origin") or "all"),
                installed=_optional_bool(params.get("installed"), "installed"),
                updatable=_optional_bool(params.get("updatable"), "updatable"),
                sort=str(params.get("sort") or "relevance"),
                page=params.get("page") or 1,
                page_size=params.get("page_size") or 20,
            )
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data=payload)

    @extend_schema(responses=get_default_response_schema())
    @action(detail=False, methods=["get"], url_path="updates")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def updates(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件更新检测

        返回已安装运行时插件在目录中存在更高兼容版本的列表（当前版本 / 目标版本 / 变更说明 / 源）。
        """
        return ApiResponse(data=compute_updates())

    @extend_schema(responses=get_default_response_schema())
    @action(detail=False, methods=["post"], url_path="install")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def install(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """在线安装插件

        body ``{source_id, package_id, version?, enable?, force?}``：下载 → 摘要 / 清单校验 →
        经契约调用宿主安装；失败透传既有 problems 与状态码。
        """
        return self._catalog_operation(request, upgrade=False)

    @extend_schema(responses=get_default_response_schema())
    @action(detail=False, methods=["post"], url_path="upgrade")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def upgrade(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """在线升级插件

        body ``{source_id, package_id, version?}``（缺省取最新兼容版本）：经契约调用宿主升级并保留启用态。
        """
        return self._catalog_operation(request, upgrade=True)

    @staticmethod
    def _catalog_operation(request: Any, *, upgrade: bool) -> Response:
        data = request.data if isinstance(request.data, dict) else {}
        try:
            source_id = data.get("source_id")
            package_id = str(data.get("package_id") or "").strip()
            if source_id in (None, "") or not package_id:
                raise PluginMarketError(CODE_INDEX_INVALID, "缺少 source_id 或 package_id")
            actor = getattr(request, "user", None)
            if upgrade:
                payload = upgrade_from_catalog(source_id, package_id, data.get("version"), actor=actor)
            else:
                payload = install_from_catalog(
                    source_id,
                    package_id,
                    data.get("version"),
                    enable=_body_bool(data.get("enable"), "enable"),
                    force=_body_bool(data.get("force"), "force"),
                    actor=actor,
                )
        except PluginMarketError as exc:
            return _error_response(exc)
        return _operation_response(payload)


class PluginMarketPluginViewSet(viewsets.ViewSet):
    """插件市场详情

    单插件详情查询与登录用户评价提交。
    """

    @extend_schema(responses=get_default_response_schema())
    def retrieve(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件详情

        返回多源聚合主条目、全部版本（含兼容标注）、安装态 / 授权态、评价汇总与最近评价。
        """
        try:
            payload = get_plugin_detail(str(kwargs.get("pk") or ""), request.query_params.get("source_id"))
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data=payload)

    @extend_schema(responses=get_default_response_schema())
    @action(detail=True, methods=["post"], url_path="reviews", throttle_classes=[PluginMarketReviewThrottle])  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def review(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """提交插件评价

        body ``{rating, content}``：评分 1~5 整数、内容 ≤ 2000 字；每用户每插件覆盖更新。
        """
        data = request.data if isinstance(request.data, dict) else {}
        try:
            review = upsert_review(
                str(kwargs.get("pk") or ""),
                getattr(request, "user", None),
                rating=data.get("rating"),
                content=data.get("content", ""),
            )
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data={"ok": True, "review": review})


class PluginMarketSourceViewSet(viewsets.ViewSet):
    """插件源管理

    插件源列表、新增 / 修改 / 删除、刷新与测试连接。
    """

    @extend_schema(responses=get_default_response_schema())
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件源列表

        返回全部插件源（含官方源、刷新状态与 Token 掩码态，不含明文 Token）。
        """
        sources = [serialize_source(source) for source in list_sources()]
        return ApiResponse(data={"ok": True, "sources": sources, "total": len(sources)})

    @extend_schema(responses=get_default_response_schema())
    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """新增插件源

        body ``{name, source_type, url?, config?, allow_private_network?, enabled?, priority?}``；
        校验类型 / URL / 配置与名称唯一。
        """
        try:
            source = create_source(request.data)
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data={"ok": True, "source": serialize_source(source)})

    @extend_schema(responses=get_default_response_schema())
    def partial_update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """修改插件源

        官方源仅可修改 ``enabled``；自定义源可改名称 / 类型 / URL / 配置 / 私网开关 / 优先级。
        """
        try:
            source = update_source(str(kwargs.get("pk") or ""), request.data)
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data={"ok": True, "source": serialize_source(source)})

    @extend_schema(responses=get_default_response_schema())
    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除插件源

        删除自定义源（级联删条目、评价保留）；官方源不可删除，返回 409（``XADM-PKG-445``）。
        """
        try:
            source = get_source(str(kwargs.get("pk") or ""))
            delete_source(source)
        except PluginMarketError as exc:
            status = 409 if exc.code == CODE_SOURCE_CONFIG else _failure_status({"problems": [exc.to_problem()]})
            return _error_response(exc, status=status)
        return ApiResponse(data={"ok": True, "id": source.pk, "name": source.name})

    @extend_schema(responses=get_default_response_schema())
    @action(detail=True, methods=["post"], url_path="refresh")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def refresh(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """刷新插件源

        立即刷新单源（失败保留旧快照并写 ``last_error``）；返回条目数与刷新结果。
        """
        try:
            source = get_source(str(kwargs.get("pk") or ""))
        except PluginMarketError as exc:
            return _error_response(exc)
        return _operation_response(refresh_source(source))

    @extend_schema(responses=get_default_response_schema())
    @action(detail=True, methods=["post"], url_path="test")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def test(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """测试插件源

        仅探测拉取与解析、不落库（表单「测试连接」）。
        """
        try:
            source = get_source(str(kwargs.get("pk") or ""))
        except PluginMarketError as exc:
            return _error_response(exc)
        return _operation_response(test_source(source))


class PluginMarketReviewViewSet(viewsets.ViewSet):
    """插件评价审核

    管理端评价列表与隐藏 / 恢复审核。
    """

    @extend_schema(responses=get_default_response_schema())
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """插件评价列表

        支持按 ``status``（published / hidden）与 ``package_id`` 过滤，分页上限 100。
        """
        params = request.query_params
        try:
            payload = list_reviews(
                status=params.get("status"),
                package_id=params.get("package_id"),
                page=params.get("page") or 1,
                page_size=params.get("page_size") or 20,
            )
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data=payload)

    @extend_schema(responses=get_default_response_schema())
    def partial_update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """审核插件评价

        body ``{status}``：仅支持 ``published`` / ``hidden``，审核操作写入插件审计。
        """
        data = request.data if isinstance(request.data, dict) else {}
        try:
            review = moderate_review(kwargs.get("pk"), data.get("status"), actor=getattr(request, "user", None))
        except PluginMarketError as exc:
            return _error_response(exc)
        return ApiResponse(data={"ok": True, "review": review})
