#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据集校验：过滤条件（filters）与数据集整体（保存侧 / 执行侧共用）。

安全边界（保存与执行双侧校验，禁原生 SQL）：
- op 白名单固定九种；``in`` 取值个数与条件条数各有上限；
- 过滤字段必须在字段白名单内，请求级过滤（``user_obj`` 非空）还要与浏览者
  字段权限求交（否则可用过滤条件二分推断隐藏列分布）；
- 取值必须能按字段类型转换（JSON 路径列按显式类型标注校验）。

白名单与字段权限来自 ``dataset_fields``，本模块只做判定、不改数据。
"""

from typing import Any

from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db.models import CharField, DateField, DateTimeField, TextField
from django.utils.translation import gettext_lazy as _

from dataset.utils.columns import parse_column, visible_root_of
from dataset.utils.dataset_fields import (
    NUMERIC_FIELD_CLASSES,
    available_fields,
    get_whitelisted_model,
    viewer_visible_fields,
)

ALLOWED_OPS = ("exact", "in", "gte", "gt", "lte", "lt", "contains", "startswith", "isnull")
ROW_LIMIT_CAP = 5000
#: 单次 filters 条件数上限：请求级过滤是无状态二分探测的入口，条数不设限时
#: 深度嵌套 / 超长条件列表可放大查询开销（与受控 lookup 的上限同口径）
FILTER_LIMIT = 20
#: 单个 ``in`` 条件的取值个数上限：``in`` 的 SQL 参数按元素线性展开，
#: 上万个取值会把单条 SQL 撑成超长 IN 列表（解析开销与参数上限风险）
FILTER_IN_VALUES_LIMIT = 500


def _check_fields(bound_model: str, fields: Any, allow_empty: Any = True) -> None:
    """列清单校验：模型字段（白名单）或 JSON 路径（根字段白名单 + JSONField）。"""
    model = get_whitelisted_model(bound_model)
    whitelist = set(available_fields(bound_model))
    for field in fields or []:
        parse_column(model, field, whitelist)
    if not allow_empty and not fields:
        raise ValidationError(_("Dataset columns cannot be empty"))


#: 仅文本字段支持的匹配类运算符（整数/布尔/日期列上 PostgreSQL 直接报
#: ``operator does not exist``，此前保存成功、执行 500）
TEXT_ONLY_OPS = ("contains", "startswith")


def _filter_values(op: str, value: Any) -> list[Any]:
    """参与类型校验的取值清单（isnull 不取值；in 逐项校验）。"""
    if op == "isnull":
        return []
    if op == "in":
        return list(value or [])
    return [value]


def _check_text_op(spec: Any, op: str, model: Any) -> None:
    if op not in TEXT_ONLY_OPS:
        return
    if spec.is_json:
        if spec.value_type and spec.value_type != "text":
            raise ValidationError(_("Filter op {} requires a text field: {}").format(op, spec.raw))
        return
    field = model._meta.get_field(spec.path)
    if not isinstance(field, (CharField, TextField)):
        raise ValidationError(_("Filter op {} requires a text field: {}").format(op, spec.raw))


def _check_json_values(spec: Any, values: Any) -> None:
    """JSON 路径列按显式类型标注校验取值（|number / |date 的坏值执行期必炸）。"""
    if spec.value_type == "number":
        for item in values:
            if isinstance(item, bool) or item in (None, ""):
                continue
            try:
                float(item)
            except (TypeError, ValueError):
                raise ValidationError(_("Filter value does not match field type: {}").format(item)) from None
    elif spec.value_type == "date":
        from django.utils.dateparse import parse_date

        for item in values:
            if item in (None, ""):
                continue
            if parse_date(str(item)) is None:
                raise ValidationError(_("Filter value does not match field type: {}").format(item))


def _check_model_values(model: Any, spec: Any, op: str, values: Any) -> None:
    field = model._meta.get_field(spec.path)
    for item in values:
        try:
            field.get_prep_value(item)
        except (ValidationError, ValueError, TypeError):
            raise ValidationError(_("Filter value does not match field type: {}").format(item)) from None


def validate_filters(bound_model: str, filters: Any, user_obj: Any = None, strict: bool = False) -> None:
    """filters: [{field, op, value}]；field 在白名单、op 在白名单、op 与字段类型匹配、
    value 能按字段类型转换。

    保存侧与执行侧共用本函数：执行侧同样跑一遍，存量脏配置（本校验上线前保存的）
    会得到可读的 1001，而不是 500。

    ``user_obj``：请求级 filters（execute / aggregate 的 ``filters``）必须传入浏览者，
    字段面与浏览者可见字段（``viewer_visible_fields``）求交——否则无该列字段权限的
    用户可用过滤条件反复二分，推断隐藏列的分布（聚合侧的 fail-closed 口径已按同
    一安全模型处理）。数据集定义内的 filters 是创建者的显式取数范围，保存侧与
    执行侧均不传 user（不随浏览者变化）。
    """
    if not filters:
        return
    if not isinstance(filters, list):
        raise ValidationError(_("Invalid dataset filters"))
    if len(filters) > FILTER_LIMIT:
        raise ValidationError(_("Too many dataset filters (max {})").format(FILTER_LIMIT))
    model = get_whitelisted_model(bound_model)
    whitelist = set(available_fields(bound_model))
    visible = viewer_visible_fields(bound_model, user_obj, strict=strict) if user_obj is not None else None
    for item in filters:
        if not isinstance(item, dict) or not item.get("field") or not item.get("op"):
            raise ValidationError(_("Invalid dataset filters"))
        spec = parse_column(model, item["field"], whitelist)
        if visible is not None and visible_root_of(spec) not in visible:
            raise ValidationError(_("No field permission for {}.{}").format(bound_model, spec.raw))
        if item["op"] not in ALLOWED_OPS:
            raise ValidationError(_("Filter op {} is not allowed").format(item["op"]))
        if item["op"] == "in":
            if not isinstance(item.get("value"), (list, tuple)):
                raise ValidationError(_("Filter op in requires a list value"))
            if len(item["value"]) > FILTER_IN_VALUES_LIMIT:
                raise ValidationError(_("Too many values in filter op in (max {})").format(FILTER_IN_VALUES_LIMIT))
        if item["op"] == "isnull" and not isinstance(item.get("value"), bool):
            raise ValidationError(_("Filter op isnull requires a boolean value"))
        _check_text_op(spec, item["op"], model)
        values = _filter_values(item["op"], item.get("value"))
        if spec.is_json:
            _check_json_values(spec, values)
        else:
            _check_model_values(model, spec, item["op"], values)


def validate_dataset(instance: Any) -> None:
    """保存侧整体校验（模型/列/过滤/排序/limit/config）。"""
    model = get_whitelisted_model(instance.bound_model)
    whitelist = set(available_fields(instance.bound_model))
    _check_fields(instance.bound_model, instance.columns, allow_empty=False)
    validate_filters(instance.bound_model, instance.filters)
    if instance.ordering:
        field = instance.ordering.lstrip("-")
        if field not in (instance.columns or []):
            raise ValidationError(_("Ordering field must be in columns"))
        parse_column(model, field, whitelist)
    if not (0 < int(instance.row_limit) <= ROW_LIMIT_CAP):
        raise ValidationError(_("Row limit must be between 1 and {}").format(ROW_LIMIT_CAP))
    config = instance.config if isinstance(instance.config, dict) else {}
    date_field = str(config.get("date_field") or "")
    if not date_field:
        return
    spec = parse_column(model, date_field, whitelist)
    if spec.is_json:
        # JSON 趋势字段必须带 |date 标注且在 columns 内（与聚合分桶要求同源）
        if spec.value_type != "date":
            raise ValidationError(_("JSON trend field requires |date type: {}").format(spec.raw))
        if spec.raw not in (instance.columns or []):
            raise ValidationError(_("Trend field must be in columns"))
    elif date_field not in whitelist:
        raise ValidationError(_("Field {}.{} is not available for datasets").format(instance.bound_model, date_field))
    else:
        try:
            model_field = model._meta.get_field(spec.raw)
        except Exception:  # noqa: BLE001 历史列失配由 parse_column 兜底
            model_field = None
        if model_field is not None and not isinstance(model_field, (DateField, DateTimeField)):
            raise ValidationError(_("Trend field must be a date or datetime field: {}").format(date_field))


def _check_numeric(model: Any, field: str, whitelist: Any = None) -> Any:
    """sum/avg 取值字段：模型数值字段，或带 ``|number`` 标注的 JSON 路径。"""
    spec = parse_column(model, field, whitelist)
    if spec.is_json:
        if spec.value_type != "number":
            raise ValidationError(_("Field {} is not numeric, cannot aggregate").format(spec.raw))
        return spec
    try:
        model_field = model._meta.get_field(spec.raw)
    except FieldDoesNotExist as exc:
        raise ValidationError(_("Field {} is not available for datasets").format(spec.raw)) from exc
    if model_field.__class__.__name__ not in NUMERIC_FIELD_CLASSES:
        raise ValidationError(_("Field {} is not numeric, cannot aggregate").format(spec.raw))
    return spec
