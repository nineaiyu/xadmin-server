#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据集执行与聚合：行数据 / 图表数据源 / 卡片级布局过滤（自 dataset 拆分）。

``execute_dataset`` / ``aggregate_dataset`` 是所有数据集消费路径（HTTP 视图、
WS 仪表盘/大屏推送、Celery 定时报表、NL 查数）的唯一执行入口，统一经
``with_statement_timeout`` 挂 PostgreSQL 语句超时——慢查询保护在入口收口，
不依赖各调用点自行设置。

安全口径与保存侧同源（见 ``dataset.utils.dataset``）：字段白名单 + 行级数据权限 +
字段权限叠加，聚合分组/取值字段必须对浏览者可见（fail-closed 报错）。
"""

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Avg, Count, DateTimeField, Sum
from django.db.models.functions import Trunc
from django.utils.translation import gettext_lazy as _

from common.core.mask import apply_output_mask, masked_fields_for
from dataset.utils.columns import date_bucket_expression, expression_of, parse_column, visible_root_of
from dataset.utils.dataset import (
    AGGREGATE_BUCKET_LIMIT,
    ALLOWED_DATE_TRUNC,
    ALLOWED_METRICS,
    ROW_LIMIT_CAP,
    _check_numeric,
    _group_label,
    available_fields,
    build_queryset,
    get_whitelisted_model,
    viewer_visible_fields,
)

#: 「已挂语句超时」标记：守护测试据此断言所有数据集执行入口都经
#: ``with_statement_timeout`` 包装（见 tests/integration/dataset/
#: test_dataset_query_timeout.py）。新增执行入口必须复用该装饰器。
TIMEOUT_WRAPPED_ATTR = "__dataset_timeout_wrapped__"


@contextmanager
def statement_timeout_scope() -> Iterator[None]:
    """数据集执行统一语句超时（PostgreSQL ``SET LOCAL statement_timeout``）。

    覆盖全部消费路径：HTTP execute/aggregate、WS 仪表盘/大屏推送、Celery
    定时报表渲染——这些路径的连接来源不同（web 工作线程 / WS 线程执行器 /
    celery worker 进程），但都走 default 别名的线程本地连接，此处取
    ``connection`` 即作用于当前线程的连接。

    ``SET LOCAL`` 仅在事务内生效：``atomic`` 保证无外层事务的路径（WS /
    Celery 不受 ATOMIC_REQUESTS 约束）也有事务包裹，超时随事务结束干净恢复；
    HTTP 路径嵌套 atomic 即 savepoint，无害。超时设置失败 fail-closed
    （异常上抛，不吞）：慢查询保护优先于本次查询可用性，宁可报错也不静默
    跑无超时查询。
    """
    from django.conf import settings
    from django.db import connection, transaction

    if connection.vendor != "postgresql":
        # 非 PG 后端无语句超时机制（如 sqlite 测试档），不在本保护面内
        yield
        return
    timeout_ms = int(getattr(settings, "DATASET_QUERY_TIMEOUT_MS", 30000) or 0)
    if timeout_ms <= 0:
        # 显式配置「0 = 不限」是运维的主动选择，不是设置失败
        yield
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = %s", [timeout_ms])
        yield


def with_statement_timeout[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """装饰器：数据集执行/聚合入口统一挂语句超时。

    超时挂在执行函数本身而非各调用点：WS 推送（execute_card）与 Celery
    报表（_render_workbook）等新调用方自动获得保护，不再依赖每个入口
    各写一遍（HTTP 视图层的历史做法漏掉了非 HTTP 路径）。
    """

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with statement_timeout_scope():
            return func(*args, **kwargs)

    setattr(wrapper, TIMEOUT_WRAPPED_ATTR, True)
    return wrapper


def _request_context() -> Any:
    """当前线程请求（HTTP / WS 有值，celery 定时报表为 None）：仅用于原文通道豁免判定。"""
    from server.utils import get_current_request

    return get_current_request()


def _mask_rows(rows: Any, model: Any, user_obj: Any) -> Any:
    """逐行套用输出掩码：``values()`` 直出不经过序列化器，掩码必须在此显式补挂。

    字段权限（FieldPermission）与值级脱敏（DataMaskRule）是两层独立控制：只裁列
    不掩码，会让「列表/详情已掩码、数据集仍原文」成为旁路。豁免口径（超管 /
    ``?mask=false`` + 更新权限）与序列化器同源，见 ``common.core.mask``。
    """
    request = _request_context()
    for row in rows:
        apply_output_mask(row, request, user_obj, model)
    return rows


def _mask_series(series: Any, model: Any, group_spec: Any, user_obj: Any) -> Any:
    """聚合分组值套用掩码：分组列本身可能有脱敏规则（如按手机号分组）。

    ``raw`` 是下钻过滤用的原始值、``name`` 是展示值；掩码后两者必须一致替换，
    否则前端用未掩码 raw 回传过滤条件可反推原值。字段无生效规则时保持原样。
    """
    if not series or group_spec is None:
        return series
    request = _request_context()
    field_name = group_spec.root
    for item in series:
        # 趋势序列只有格式化后的 name（时间桶），无 raw；同样按分组字段规则收敛
        key = "raw" if "raw" in item else "name"
        original = item.get(key)
        flat = {field_name: original}
        apply_output_mask(flat, request, user_obj, model)
        masked = flat.get(field_name)
        if masked == original:
            continue
        item[key] = masked
        item["name"] = "" if masked is None else str(masked)
    return series


@with_statement_timeout
def execute_dataset(
    dataset: Any,
    user_obj: Any,
    count_only: bool = False,
    max_rows: int | None = None,
    extra_filters: Any = None,
    with_total: bool = True,
) -> Any:
    """执行数据集：返回白名单列的行数据（row_limit 上限）。

    输入列 = 数据集 columns ∩ 浏览者字段权限白名单（JSON 路径列按根字段收敛；
    超管/无字段配置 = 全量，显式授权即收敛）；交集为空返回空结果（不泄露行数等
    任何业务数据）。JSON 列经别名注解后重命名回列声明，行键与列头始终一致。

    ``count_only=True``：数字卡场景只取行数——全量物化 ≤row_limit 行 ×
    全列只为读 total 是纯开销，挂屏 M 张数字卡每刷新周期即 M 次全量行查询；
    此模式跳过列展开与行物化，仅 count。字段权限口径与全量路径一致：浏览者
    无任何可见字段（显式配置为空集）时 total 恒 0，不泄露行数（fail-closed）。

    ``max_rows``：外部行数上限（如报表设计的明细行数上限），与数据集 row_limit
    取小者一并下推到 SQL，避免为 Python 侧切片而全量物化；LIMIT 取行必须有
    确定排序才可复现，数据集与绑定模型均未声明排序时按主键稳定排序。

    ``extra_filters``：请求级行过滤（卡片下钻「按维度值看明细」），与数据集
    定义 filters 叠加；调用方（视图层）须先经 ``validate_filters`` 完整校验。

    ``with_total=False``：调用方不需要完整行数（如定时报表只消费前 N 行）时跳过
    全过滤集 COUNT，``total`` 返回 None——大表明细查询少一次全量计数。
    """
    queryset, model, columns = build_queryset(dataset, user_obj, extra_filters=extra_filters)
    whitelist = set(available_fields(dataset.bound_model))
    limit = min(int(dataset.row_limit or 1000), ROW_LIMIT_CAP)
    if max_rows is not None:
        limit = min(limit, max_rows)
    strict = str(getattr(dataset, "field_permission_mode", "inherit")) == "strict"
    if count_only:
        visible = viewer_visible_fields(dataset.bound_model, user_obj, strict=strict)
        if visible is not None and not visible:
            return {"columns": [], "rows": [], "total": 0, "limit": limit}
        return {"columns": [], "rows": [], "total": queryset.count(), "limit": limit}
    specs = [parse_column(model, column, whitelist) for column in columns]
    visible = viewer_visible_fields(dataset.bound_model, user_obj, strict=strict)
    if visible is not None:
        specs = [spec for spec in specs if visible_root_of(spec) in visible]
    if not specs:
        return {"columns": [], "rows": [], "total": 0, "limit": limit}
    alias_map = {spec.alias: spec.raw for spec in specs if spec.alias != spec.raw}
    if max_rows is not None and not queryset.ordered:
        # 行数上限下推到 SQL 后，LIMIT 取行依赖数据库返回顺序则不可复现：
        # 数据集未声明排序且绑定模型无默认排序时按主键稳定取行
        queryset = queryset.order_by("pk")
    rows = list(queryset.values(*[spec.alias for spec in specs])[:limit])
    if alias_map:
        rows = [{alias_map.get(key, key): value for key, value in row.items()} for row in rows]
    rows = _mask_rows(rows, model, user_obj)
    total = queryset.count() if with_total else None
    return {"columns": [spec.raw for spec in specs], "rows": rows, "total": total, "limit": limit}


def _trend_series(
    queryset: Any, annotation: Any, model: Any, group_spec: Any, group_by: str, date_trunc: Any
) -> list[Any]:
    """时间桶序列（趋势图）：JSON 日期列 Substr 前缀分桶，DateTime 列 Trunc 分桶后 strftime。"""
    if date_trunc not in ALLOWED_DATE_TRUNC:
        raise ValidationError(_("Date trunc {} is not allowed").format(date_trunc))
    if group_spec.is_json:
        # JSON 日期列：Substr 前缀即桶（桶名与模型字段路径同格式，无需 Python 再格式化）
        rows = (
            queryset.annotate(bucket_name=date_bucket_expression(group_spec, date_trunc))
            .values("bucket_name")
            .annotate(agg_value=annotation)
            .order_by("bucket_name")
            .values("bucket_name", "agg_value")[:AGGREGATE_BUCKET_LIMIT]
        )
        return [
            {
                "name": row["bucket_name"] or "",
                "value": row["agg_value"] if row["agg_value"] is not None else 0,
            }
            for row in rows
        ]
    model_field = model._meta.get_field(group_spec.root)
    if not isinstance(model_field, DateTimeField):
        raise ValidationError(_("Field {} is not a datetime, cannot trend").format(group_spec.raw))
    # Django 6：values(kw=注解别名) 的字符串引用被拒，统一用位置式 values；
    # 必须先 values(桶) 再 annotate 聚合（GROUP BY 桶），顺序颠倒会按
    # (桶, 聚合值) 联合分组——每桶裂成多行，趋势图出现重复数据点
    fmt = "%Y-%m" if date_trunc == "month" else "%Y-%m-%d"
    rows = (
        queryset.annotate(bucket_name=Trunc(group_by, date_trunc))
        .values("bucket_name")
        .annotate(agg_value=annotation)
        .order_by("bucket_name")
        .values("bucket_name", "agg_value")[:AGGREGATE_BUCKET_LIMIT]
    )
    return [
        {
            "name": row["bucket_name"].strftime(fmt) if row["bucket_name"] else "",
            "value": row["agg_value"] if row["agg_value"] is not None else 0,
        }
        for row in rows
    ]


@with_statement_timeout
def aggregate_dataset(
    dataset: Any,
    user_obj: Any,
    group_by: Any,
    metric: Any = "count",
    date_trunc: Any = None,
    value_field: Any = None,
    extra_filters: Any = None,
) -> Any:
    """聚合：图表卡片数据源。输出 [{name, raw, value}]（桶上限 365；raw 为分组
    原始值，供卡片下钻过滤，趋势/单桶序列无 raw）。

    - group_by 为空 = 无分组纯聚合（NL 查数「一共有多少个」等）：单桶输出，name 为「总计」；
    - date_trunc（day/month）仅对 DateTime 字段生效：按时间桶分组（趋势），需 group_by；
    - metric: count / sum / avg（sum、avg 仅数值字段，value_field 必填且在白名单）；
    - extra_filters：请求级行过滤（卡片联动），与数据集定义 filters 叠加，
      校验口径由视图层 ``validate_filters`` 负责；
    - 字段权限叠加：分组/取值字段必须对浏览者可见，否则聚合结果
      会绕过列白名单泄露隐藏字段（如薪酬求和），fail-closed 报错。
    """
    if metric not in ALLOWED_METRICS:
        raise ValidationError(_("Metric {} is not allowed").format(metric))
    model = get_whitelisted_model(dataset.bound_model)
    whitelist = set(available_fields(dataset.bound_model))
    group_spec = parse_column(model, group_by, whitelist) if group_by else None
    if group_spec is not None and group_spec.is_json and group_by not in (dataset.columns or []):
        # JSON 分组列不在数据集列中时 build_queryset 不会为其建注解，values() 会抛 FieldError
        raise ValidationError(_("Field {} is not available for datasets").format(group_by))
    # JSON 趋势列必须带 |date 标注（值契约 YYYY-MM-DD，分桶走 Substr 前缀截断）
    if date_trunc and group_spec is not None and group_spec.is_json and group_spec.value_type != "date":
        raise ValidationError(_("JSON trend column requires |date type: {}").format(group_spec.raw))

    strict = str(getattr(dataset, "field_permission_mode", "inherit")) == "strict"
    visible = viewer_visible_fields(dataset.bound_model, user_obj, strict=strict)
    if visible is not None:
        if group_spec is not None and visible_root_of(group_spec) not in visible:
            raise ValidationError(_("No field permission for {}.{}").format(dataset.bound_model, group_spec.raw))
        if value_field:
            value_visible = parse_column(model, value_field, whitelist)
            if visible_root_of(value_visible) not in visible:
                raise ValidationError(_("No field permission for {}.{}").format(dataset.bound_model, value_visible.raw))

    queryset, __, __ = build_queryset(dataset, user_obj, extra_filters=extra_filters)
    annotation = Count("pk")
    if metric in ("sum", "avg"):
        if not value_field:
            raise ValidationError(_("Value field is required for aggregation"))
        value_spec = _check_numeric(model, value_field, whitelist)
        # 聚合值本身无法掩码：对当前浏览者已生效掩码规则的字段做 sum/avg 会直接
        # 泄露原值分布，必须 fail-closed（count 不暴露字段值，不受影响）
        if value_spec.root in masked_fields_for(model, _request_context(), user_obj):
            raise ValidationError(_("Masked field {} cannot be aggregated").format(value_spec.raw))
        # 模型字段用字段名引用；JSON 路径用 Cast 表达式（数值比较与聚合同一口径）
        expression = expression_of(value_spec) or value_spec.root
        annotation = Sum(expression) if metric == "sum" else Avg(expression)

    if not group_by:
        # 无分组纯聚合：单桶（趋势/分组语义不成立，date_trunc 忽略）
        aggregated = queryset.aggregate(agg_value=annotation).get("agg_value")
        return {
            "name": "",
            "metric": metric,
            "series": [{"name": str(_("Total")), "value": aggregated if aggregated is not None else 0}],
        }

    if group_spec is None:
        # 分组字段已由 parse_column 校验（非法即抛错），此处仅收窄类型、同文案兜底
        raise ValidationError(_("Field {} is not available for datasets").format(group_by))

    if date_trunc:
        series = _trend_series(queryset, annotation, model, group_spec, group_by, date_trunc)
    else:
        # 分组标签走字段元数据映射：布尔 → 启用/禁用、choices → display 文案；
        # JSON 路径列无字段元数据 → 原始值（_group_label(value, None) 同口径）
        group_field = None if group_spec.is_json else model._meta.get_field(group_spec.root)
        queryset = queryset.values(group_spec.alias).annotate(agg_value=annotation).order_by("-agg_value")
        rows = queryset.values(group_spec.alias, "agg_value")[:AGGREGATE_BUCKET_LIMIT]
        series = [
            {
                "name": _group_label(row[group_spec.alias], group_field),
                # 原始分组值（下钻过滤用）：name 经字段元数据映射（布尔/choices），
                # 与过滤所需原值可能不同；趋势序列无 raw（时间桶无单值等值语义）
                "raw": row[group_spec.alias],
                "value": row["agg_value"] if row["agg_value"] is not None else 0,
            }
            for row in rows
        ]
    series = _mask_series(series, model, group_spec, user_obj)
    return {"name": group_by, "metric": metric, "series": series}


def filter_layout_for_user(layout: Any, user: Any, owner_id: Any = None) -> list[Any]:
    """卡片级权限过滤（仪表盘读取侧）：allowed_roles 空 = 全员可见；非空要求浏览者命中其一。

    - 超管全量可见（旁路，与数据权限口径一致）；
    - 创建者本人全量可见：卡片级授权用于「限制他人可见」，不能把创建者自己
      过滤掉（否则保存后响应丢卡，下一次保存布局会把该卡从库里删掉）；
    - 匿名/未认证 → 空布局（fail-closed，路由层已拦截，此处兜底）；
    - **非 dict 项一律丢弃**（fail-closed）：历史 / 手改布局里可能混入字符串等
      脏项，后续 ``card.get(...)`` 会抛 AttributeError 让整页（或整帧推送）500；
      这种项既不可渲染也不可判权限，与「不可见」同处理。
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return []
    cards = [card for card in (layout or []) if isinstance(card, dict)]
    if getattr(user, "is_superuser", False):
        return cards
    if owner_id is not None and str(getattr(user, "pk", "")) == str(owner_id):
        return cards
    from common.core.roles import user_role_codes

    role_codes = user_role_codes(user)
    return [
        card for card in cards if not card.get("allowed_roles") or role_codes & set(card.get("allowed_roles") or [])
    ]
