#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据集执行服务：ORM 查询构建 + 数据权限过滤。

字段面（模型/字段白名单、设计器元数据、浏览者字段权限）在
:mod:`dataset.utils.dataset_fields`，过滤条件与数据集整体校验在
:mod:`dataset.utils.dataset_validation`；本模块保留查询构建与可见域，并按既有
公开面再导出上述两模块的名字（``from dataset.utils.dataset import validate_filters``
等调用路径不变）。

安全边界（保存与执行双侧校验，禁原生 SQL）：
- 模型白名单 = ModelLabelField DATA 根节点（与数据权限编辑器同源）；
- 字段白名单 = 对应模型的 DATA 子节点；过滤字段/排序字段/聚合字段同样受限；
- op 白名单固定九种；聚合 metric 限 count/sum/avg，sum/avg 仅数值字段；
- 行级过滤走既有入口 `get_filter_queryset`（fail-closed：无授权 → none()）；
- 输出列叠加浏览者字段权限白名单。
"""

from typing import TYPE_CHECKING, Any

from django.db.models import BooleanField, F
from django.utils.translation import gettext_lazy as _

from dataset.utils.columns import annotations_for, parse_column, resolve_columns, visible_root_of
from dataset.utils.dataset_fields import (  # noqa: F401  再导出：保持既有调用面
    DATASET_META_CACHE_KEY,
    DATASET_META_CACHE_TTL,
    NUMERIC_FIELD_CLASSES,
    available_fields,
    available_models,
    designer_meta_payload,
    get_whitelisted_model,
    numeric_columns_of,
    viewer_visible_fields,
)
from dataset.utils.dataset_validation import (  # noqa: F401  再导出：保持既有调用面
    ALLOWED_OPS,
    FILTER_IN_VALUES_LIMIT,
    FILTER_LIMIT,
    ROW_LIMIT_CAP,
    _check_fields,
    _check_json_values,
    _check_model_values,
    _check_numeric,
    _check_text_op,
    _filter_values,
    validate_dataset,
    validate_filters,
)

ALLOWED_METRICS = ("count", "sum", "avg")
ALLOWED_DATE_TRUNC = ("day", "month")
AGGREGATE_BUCKET_LIMIT = 365

# 显式导出面：字段/校验实现已拆到 dataset_fields / dataset_validation，本模块按
# 既有调用面再导出（mypy no_implicit_reexport 也据此认定导出）。
__all__ = [
    "AGGREGATE_BUCKET_LIMIT",
    "ALLOWED_DATE_TRUNC",
    "ALLOWED_METRICS",
    "ALLOWED_OPS",
    "DATASET_META_CACHE_KEY",
    "DATASET_META_CACHE_TTL",
    "FILTER_IN_VALUES_LIMIT",
    "FILTER_LIMIT",
    "NUMERIC_FIELD_CLASSES",
    "ROW_LIMIT_CAP",
    "_check_fields",
    "_check_json_values",
    "_check_model_values",
    "_check_numeric",
    "_check_text_op",
    "_filter_values",
    "aggregate_dataset",
    "available_fields",
    "available_models",
    "build_queryset",
    "dataset_visible_to",
    "designer_meta_payload",
    "execute_dataset",
    "filter_layout_for_user",
    "get_whitelisted_model",
    "numeric_columns_of",
    "validate_dataset",
    "validate_filters",
    "viewer_visible_fields",
    "visible_dataset_queryset",
]


def _group_label(value: Any, model_field: Any = None) -> str:
    """分组名：布尔与枚举码走可读文案（i18n / choices display）；仅 None 落空串。

    直接 ``str(value)`` 会把原始值画进图例：布尔字段出现两个同名「True」、
    枚举码（如性别）只显示裸码「0」。False/0 等合法 falsy 分组值在映射后保留。
    """
    if value is None:
        return ""
    if model_field is not None:
        if isinstance(model_field, BooleanField):
            return str(_("Enabled") if value else _("Disabled"))
        try:
            label = dict(model_field.flatchoices or []).get(value)
        except TypeError:  # 分组值不可哈希（JSON 等复杂类型）→ 回落原始字符串
            label = None
        if label is not None:
            return str(label)
    return str(value)


def build_queryset(dataset: Any, user_obj: Any, extra_filters: Any = None) -> Any:
    """执行侧查询构建：白名单复核 → JSON 列注解 → filters → 排序 → 数据权限过滤。

    JSON 路径列统一注解为 ``json_<根>_<键>`` 别名：筛选 / 排序 / 分组全部走别名，
    使 ``|number`` 标注列的比较与聚合作用于 Cast 表达式（跨库语义一致）。
    **filter / ordering 引用到的 JSON 路径同样按需注解**：条件字段不要求出现在
    ``columns`` 里（请求级过滤按维度值取明细时本就如此），缺注解会让
    ``queryset.filter(json_xxx__...)`` 抛 FieldError 变成 500。
    数据权限过滤 fail-closed（无授权 → none()）。

    字段权限收口（P0-04）：
    - 返回的 ``columns`` 按浏览者可见字段（``viewer_visible_fields``）裁剪——
      NL 查数等不经 ``execute_dataset`` 的调用方直接 ``values(*columns)`` 取数，
      不裁剪就把字段权限旁路成「隐藏列原值直读」；``execute_dataset`` 自己的
      再裁剪与本处交集后语义不变；
    - ``extra_filters``（请求级过滤）按浏览者可见字段校验——无字段权限的列
      不得作为过滤条件，否则可用 ``gte/lt`` 二分推断隐藏列分布；
    - ``dataset.filters`` 是创建者的显式取数范围（保存侧与执行侧均不随浏览者
      变化），保持不带 ``user_obj`` 校验。
    """
    model = get_whitelisted_model(dataset.bound_model)
    whitelist = set(available_fields(dataset.bound_model))
    specs = resolve_columns(model, dataset.columns, whitelist)
    strict = str(getattr(dataset, "field_permission_mode", "inherit")) == "strict"
    validate_filters(dataset.bound_model, dataset.filters)
    if extra_filters:
        validate_filters(dataset.bound_model, extra_filters, user_obj=user_obj, strict=strict)

    visible = viewer_visible_fields(dataset.bound_model, user_obj, strict=strict)
    if visible is not None:
        specs = [spec for spec in specs if visible_root_of(spec) in visible]
    if not specs:
        # 无任何可见列：直接空集——values() 无参会退回模型全字段，反而放大暴露面
        return model.objects.none(), model, []

    columns = [spec.raw for spec in specs]
    conditions = list(dataset.filters or []) + list(extra_filters or [])
    condition_specs = [parse_column(model, item["field"], whitelist) for item in conditions]
    ordering_spec = parse_column(model, dataset.ordering.lstrip("-"), whitelist) if dataset.ordering else None
    annotation_specs = [*specs, *condition_specs]
    if ordering_spec is not None:
        annotation_specs.append(ordering_spec)
    # 同一路径在 columns / filters / ordering 里重复出现时按别名去重（dict 天然合并）
    annotations = annotations_for(annotation_specs)
    queryset = model.objects.all()
    if annotations:
        queryset = queryset.annotate(**annotations)
    for item, spec in zip(conditions, condition_specs, strict=True):
        queryset = queryset.filter(**{f"{spec.alias}__{item['op']}": item.get("value")})
    if ordering_spec is not None:
        ordering = str(dataset.ordering)
        descending = ordering.startswith("-")
        alias = ordering_spec.alias
        # 显式 NULLS LAST：PG 对 DESC 默认 NULLS FIRST、sqlite 把 NULL 当最小值排最后，
        # 两侧默认相反（nightly PG 档首轮暴露）。JSON 缺键行的契约是「缺键不参与数值
        # 列」，排序必须与缺省方向解耦；sqlite ≥3.30 起支持 NULLS FIRST/LAST。
        direction = F(alias).desc(nulls_last=True) if descending else F(alias).asc(nulls_last=True)
        queryset = queryset.order_by(direction)
    # 行级数据权限：fail-closed 继承数据权限编译器（无授权 → none()）
    from common.core.filter import get_filter_queryset

    return get_filter_queryset(queryset, user_obj), model, columns


def visible_dataset_queryset(user_obj: Any) -> Any:
    """数据集可见域：``personal`` 仅创建者、``shared`` 全员；超管全量。

    与 ``DatasetViewSet.get_queryset`` 读侧同口径（定义类资源不做行级数据权限
    过滤）。判定单源在 ``dataset.models.visibility``，报表等「引用数据集但不经
    数据集视图取对象」的链路必须复用它，否则只校验存在性就能绑定他人的个人数据集。
    """
    from dataset.models.dataset import Dataset
    from dataset.models.visibility import visible_queryset

    return visible_queryset(Dataset.objects.all(), user_obj)


def dataset_visible_to(user_obj: Any, dataset_pk: Any) -> bool:
    """该用户是否可见指定数据集（保存侧与执行侧共用的 fail-closed 判定）。"""
    if not dataset_pk:
        return False
    return bool(visible_dataset_queryset(user_obj).filter(pk=dataset_pk).exists())


# 执行 / 聚合 / 卡片级布局过滤拆至 dataset_query（仅行数门禁）：经模块级 __getattr__
# 再导出，保持既有 ``from dataset.utils.dataset import execute_dataset`` 调用面
# （实现模块反向依赖本模块的白名单与查询构建，直接 import 会成环）。
_EXECUTION_EXPORTS = ("execute_dataset", "aggregate_dataset", "filter_layout_for_user")

if TYPE_CHECKING:  # 动态再导出对类型检查不可见，显式声明调用面
    from dataset.utils.dataset_query import aggregate_dataset as aggregate_dataset
    from dataset.utils.dataset_query import execute_dataset as execute_dataset
    from dataset.utils.dataset_query import filter_layout_for_user as filter_layout_for_user


def __getattr__(name: Any) -> Any:
    if name in _EXECUTION_EXPORTS:
        from dataset.utils import dataset_query

        return getattr(dataset_query, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
