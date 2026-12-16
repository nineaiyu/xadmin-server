#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""标签消费面：下拉缓存、元数据筛选字段与列表过滤/预取混入。

读写服务（打标、可见域、过滤编译）在 :mod:`system.services.tags`；本模块只承载
「消费侧」装配：标签下拉的短缓存、django-filter 字段工厂、列表过滤后端与逐行
序列化的预取 mixin——按域拆分以满足单文件行数门禁，行为不变。
"""

from typing import Any

from common.utils import get_logger
from system.services.tags import filter_by_tags, resource_key

logger = get_logger(__name__)

#: 本进程登记的「标签下拉缓存 limit 集合」：失效时按实际使用过的 limit 逐个删键，
#: 避免只删固定 limit（如 200）而其它 limit 的键等 60s TTL 才自愈；多 worker 由短 TTL 兜底
_TAG_OPTIONS_LIMITS: set[int] = set()


def tag_choice_options(limit: int = 200) -> list[Any]:
    """标签下拉选项（元数据 choices 数据源；60s 短缓存，避免每次请求查表）。"""
    from django.core.cache import cache

    from system.models.tag import Tag

    key = f"tag_choice_options_{limit}"
    try:
        cached = cache.get(key)
    except Exception:  # noqa: BLE001 缓存不可用直接查库
        cached = None
    if cached is not None:
        typed_value: list[Any] = cached
        return typed_value
    data = [(tag.name, tag.name) for tag in Tag.objects.all()[:limit]]
    try:
        cache.set(key, data, 60)
        _TAG_OPTIONS_LIMITS.add(int(limit))
    except Exception:  # noqa: BLE001
        logger.debug("cache tag options failed", exc_info=True)
    return data


def invalidate_tag_options_cache() -> None:
    """标签定义变更后失效下拉缓存（新建/改名/删除后元数据立即反映）。"""
    from django.core.cache import cache

    limits = set(_TAG_OPTIONS_LIMITS) | {200}
    for limit in limits:
        try:
            cache.delete(f"tag_choice_options_{limit}")
        except Exception:  # noqa: BLE001
            logger.debug("invalidate tag options failed", exc_info=True)


def filter_by_tag_name(queryset: Any, value: Any) -> Any:
    """django-filter 方法体：``value`` 支持逗号分隔多标签（AND 语义）。"""
    tokens = [item.strip() for item in str(value or "").split(",") if item.strip()]
    if not tokens:
        return queryset
    return filter_by_tags(queryset, queryset.model, tokens)


class TagChoiceFilter:
    """标签筛选字段工厂：``tag`` 下拉（choices 动态取自标签表，供元数据渲染）。

    用法（可打标对象的 FilterSet）：``tag = TagChoiceFilter(method="filter_tag")``
    + ``Meta.fields`` 加入 ``"tag"`` + 视图 ``filter_backends`` 挂 ``TagFilterBackend``。
    """

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        from django import forms
        from django.utils.translation import gettext_lazy as _
        from django_filters import rest_framework as filters

        class _TagValueField(forms.ChoiceField):
            """校验放宽：值可为「标签名 / 标签主键 / 逗号分隔组合」。

            与 ``filter_by_tag_name`` 的解析口径一致（主键与名称都支持、
            多标签 AND 语义）；未知标签由过滤器返回空集（fail-closed），不在此处 400——
            否则「下拉里没有的取值」（新建标签 60s 缓存窗口内、深链带主键、多标签组合）会被拦。
            """

            def valid_value(self, value: Any) -> Any:
                return True

        class _TagChoiceFilter(filters.ChoiceFilter):
            def __init__(self, *filter_args: Any, **filter_kwargs: Any) -> None:
                filter_kwargs.setdefault("label", _("Tag"))
                filter_kwargs.setdefault("method", "filter_tag")
                super().__init__(*filter_args, **filter_kwargs)

            @property
            def field(self) -> Any:
                # 每次取值重建：标签随时可新增，元数据下拉保持最新
                return _TagValueField(label=self.label, choices=tag_choice_options(), required=False)

        return _TagChoiceFilter(*args, **kwargs)


class TaggedPrefetchMixin:
    """可打标视图集的标签预取：仅在逐行序列化的 action（列表/详情/导出）预取。

    用 mixin 而非 ``prefetch_related_fields`` 是因为后者对**所有** action 生效
    （写操作/单对象操作会多一次无谓查询）；预取后 ``tags`` 字段零额外查询。

    预取用 ``Prefetch`` + ``select_related("tag")``：标签与打标关联同一轮往返取回
    （``tagged_items__tag`` 的两段式预取要两条 SQL），列表页少一次往返；关联模型
    自带 ``ordering``，标签顺序与两段式预取一致。

    预取结果用 ``to_attr`` 挂到私有属性而非 ``_prefetched_objects_cache``：
    ``GenericRelation`` 的默认预取要为每个对象重建一次关联管理器
    （``_apply_rel_filters``），20 行列表实测是该预取的 Python 大头；``to_attr``
    只做一次 ``setattr``，读侧（``tags_for_instance``）输出完全一致。
    """

    #: 需要标签数据的 action（与 BaseViewSet.auto_prefetch_actions 同口径）
    tagged_prefetch_actions = ("list", "retrieve", "export_data")

    def optimize_queryset(self, queryset: Any) -> Any:
        from django.db.models import Prefetch, QuerySet

        from system.models.tag import TaggedItem
        from system.services.tags import TAGS_PREFETCH_ATTR

        queryset = super().optimize_queryset(queryset)  # type: ignore[misc]  # 宿主 mixin 未声明同名优化钩子
        if not isinstance(queryset, QuerySet):
            return queryset
        if getattr(self, "action", None) in self.tagged_prefetch_actions:
            return queryset.prefetch_related(
                Prefetch(
                    "tagged_items",
                    queryset=TaggedItem.objects.select_related("tag"),
                    to_attr=TAGS_PREFETCH_ATTR,
                )
            )
        return queryset


class TagFilterBackend:
    """列表过滤后端：``?tag=<id|name>``（可多值，AND 语义）。

    仅对可打标模型生效（其他视图集调用即返回原 queryset，零变化）；
    与数据权限叠加执行，不绕过任何既有过滤链。
    """

    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> Any:
        from system.models.tag import TAGGABLE_MODELS

        params = request.query_params
        raw = params.getlist("tag") if hasattr(params, "getlist") else [params.get("tag")]
        # 两种写法都要支持：`?tag=A&tag=B`（多值）与 `?tag=A,B`（逗号分隔）。
        # 注意 getlist 对 `?tag=A,B` 返回的是单个未切分元素，必须逐个再切分，
        # 否则多标签会被当成一个 token（与 filterset 的 filter_by_tag_name 口径不一致，
        # 交集恒为空集）。
        tokens = [token.strip() for item in raw for token in str(item or "").split(",") if token.strip()]
        if not tokens:
            return queryset
        model = queryset.model
        if resource_key(model) not in TAGGABLE_MODELS:
            return queryset
        return filter_by_tags(queryset, model, tokens)


class TagFilterMixin:
    """可打标对象 FilterSet 的标签筛选混入：``?tag=<名称>``（多值逗号分隔，AND 语义）。

    用法：``class XxxFilter(TagFilterMixin, BaseFilterSet)`` + ``Meta.fields`` 加 ``"tag"``
    + 视图 ``extra_filter_class = [TagFilterBackend]``（元数据下拉来自 TagChoiceFilter）。
    """

    tag = TagChoiceFilter()

    def filter_tag(self, queryset: Any, name: Any, value: Any) -> Any:
        return filter_by_tag_name(queryset, value)
