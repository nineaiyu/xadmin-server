#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 二期 NL 查数核心工具。

四层防线（缺一不可）：
1. 禁原生 SQL——LLM 只产出受限 DSL（数据集/模式/白名单过滤/聚合/limit）；
2. 白名单校验——字段/op/metric/dataset 可见性任一越界即拒绝（LLM 输出按
   不可信输入处理，提示注入只能收敛到白名单闭包）；
3. 数据权限编译器强制过滤——执行走 execute/aggregate 管线
   （fail-closed）；
4. 试算预览 + limit 限幅 + 全程审计（OperationLog module=AI:nl_query）。
"""

import json
from typing import Any

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from common.core.package.availability import is_package_enabled
from common.core.response import API_SUCCESS_CODE
from common.utils import get_logger

# 数据集包被 PACKAGE_DISABLE 摘除时不导入其契约（代码仍在盘上也不执行）；
# 入口函数先按 is_package_enabled("dataset") 给出可读降级，以下名字仅在数据集可用时使用。
if is_package_enabled("dataset"):
    from dataset.contracts import (
        ALLOWED_METRICS,
        ALLOWED_OPS,
        ROW_LIMIT_CAP,
        Dataset,
        available_fields,
        get_whitelisted_model,
        parse_column,
        visible_dataset_queryset,
    )

logger = get_logger(__name__)

NL_ROW_LIMIT_CAP = 200
DSL_KEYS = {"dataset", "mode", "filters", "group_by", "metric", "date_trunc", "value_field", "limit"}

#: 预览计数探测上限：超过即标记 capped（口径为「≥ N」）
PREVIEW_PROBE_LIMIT = NL_ROW_LIMIT_CAP


def bounded_preview_count(queryset: Any, model: Any, limit: int = PREVIEW_PROBE_LIMIT) -> tuple[Any, ...]:
    """受限预览计数：取 limit+1 行判定是否截断，替代全量 ``COUNT(*)``。

    NL 解释的预览计数只是给用户看量级；全量 ``COUNT`` 在大表 + 复杂过滤下会把
    SSE 尾帧拖住（流式回答已结束却迟迟不 done）。改为 pk 投影的 LIMIT+1 探测：

    返回 ``(count, capped)``——``capped=True`` 时 ``count`` 是**下限**（真实行数 ≥ count），
    调用方在文案与载荷上都应标注「≥ N」。
    """
    pk_name = model._meta.pk.name
    rows = list(queryset.values_list(pk_name, flat=True)[: limit + 1])
    if len(rows) > limit:
        return limit, True
    return len(rows), False


def visible_datasets(user_obj: Any) -> list[Any]:
    """当前用户可见数据集（shared ∪ 本人创建；superuser 全部）。

    复用数据集域可见性单源（``visible_dataset_queryset``），避免与 REST 读侧
    各自维护一份口径后漂移；数据集包被摘除时返回空列表（能力不可用降级）。
    """
    if not is_package_enabled("dataset"):
        return []
    queryset = visible_dataset_queryset(user_obj)
    return list(queryset.values("pk", "name", "description", "bound_model", "columns", "config", "row_limit"))


def parse_llm_json(text: str) -> dict[str, Any]:
    """robust 解析 LLM 输出：剥 markdown 码栅后取首个 JSON 对象（公共实现在 ai_parse）。

    未知键（弱模型常自创 stat/order_by/sql 等）**剥离而非拒绝**：执行安全由
    validate_dsl 的白名单（只读取 DSL_KEYS 内的键）独立保证，未知键不带任何执行
    语义，整体拒绝只会让模型轻微偏差（如多余的 "stat"）导致整个请求失败。
    """
    from common.utils.ai_parse import AiOutputParseError, extract_json_object

    try:
        payload = extract_json_object(text)
    except AiOutputParseError as exc:
        raise ValidationError(_("The model returned malformed JSON")) from exc
    unknown = set(payload) - DSL_KEYS
    if unknown:
        logger.info("nl query dropped unknown DSL keys: %s", ", ".join(sorted(unknown)))
        payload = {key: value for key, value in payload.items() if key in DSL_KEYS}
    typed_value: dict[str, Any] = payload
    return typed_value


def _validate_filter_field(dataset: "Dataset", field: str, op: str, value: Any) -> None:
    """过滤字段必须在该数据集的模型白名单内（含 JSON 路径列），op 在 ALLOWED_OPS。"""
    model = get_whitelisted_model(dataset.bound_model)
    whitelist = set(available_fields(dataset.bound_model))
    parse_column(model, field, whitelist)
    if op not in ALLOWED_OPS:
        raise ValidationError(_("Filter op {} is not allowed").format(op))
    if op == "in" and not isinstance(value, (list, tuple)):
        raise ValidationError(_("Filter op in requires a list value"))
    if op == "isnull" and not isinstance(value, bool):
        raise ValidationError(_("Filter op isnull requires a boolean value"))


def validate_dsl(dsl: dict[str, Any], user_obj: Any) -> dict[str, Any]:
    """DSL 服务端全量校验（interpret 与 run 双侧执行）。返回规范化 DSL。"""
    if not is_package_enabled("dataset"):
        raise ValidationError(_("Dataset capability is unavailable"))
    if not isinstance(dsl, dict) or not dsl.get("dataset"):
        raise ValidationError(_("Invalid NL query DSL"))
    allowed_pks = {str(item["pk"]) for item in visible_datasets(user_obj)}
    if str(dsl["dataset"]) not in allowed_pks:
        raise ValidationError(_("Unknown dataset in NL query"))

    dataset = Dataset.objects.get(pk=dsl["dataset"])
    raw_mode = dsl.get("mode")
    if raw_mode is not None and not isinstance(raw_mode, str):
        raise ValidationError(_("Invalid report mode"))
    mode = raw_mode or "rows"
    if mode not in ("rows", "aggregate"):
        raise ValidationError(_("Invalid report mode"))

    filters = dsl.get("filters") or []
    if not isinstance(filters, list):
        raise ValidationError(_("Invalid dataset filters"))
    for item in filters:
        if not isinstance(item, dict):
            raise ValidationError(_("Invalid dataset filters"))
        _validate_filter_field(dataset, str(item.get("field") or ""), str(item.get("op") or ""), item.get("value"))

    raw_limit = dsl.get("limit")
    try:
        if isinstance(raw_limit, bool) or isinstance(raw_limit, float) and not raw_limit.is_integer():
            raise ValueError
        limit = int(raw_limit) if raw_limit is not None else 100
    except (TypeError, ValueError):
        raise ValidationError(_("Invalid NL query limit")) from None
    if limit <= 0:
        raise ValidationError(_("Invalid NL query limit"))
    normalized = {
        "dataset": str(dataset.pk),
        "mode": mode,
        "filters": [{"field": str(i["field"]), "op": i["op"], "value": i.get("value")} for i in filters],
        "limit": min(limit, ROW_LIMIT_CAP, NL_ROW_LIMIT_CAP, dataset.row_limit or 100),
    }
    if mode == "aggregate":
        columns = [str(col) for col in (dataset.columns or [])]
        raw_group_by = dsl.get("group_by")
        if raw_group_by is not None and not isinstance(raw_group_by, str):
            raise ValidationError(_("Invalid group by field"))
        group_by = raw_group_by or ""
        metric = dsl.get("metric") or "count"
        if metric not in ALLOWED_METRICS:
            raise ValidationError(_("Metric {} is not allowed").format(metric))
        # group_by 允许为空：无分组纯聚合（「一共有多少个」等总数类问题），执行层单桶输出；
        # 非空时必须在数据集列白名单内；date_trunc 仅在按列分组时有意义
        if group_by and group_by not in columns:
            raise ValidationError(_("Field {}.{} is not available for datasets").format(dataset.bound_model, group_by))
        normalized.update(
            {
                "group_by": group_by,
                "metric": metric,
                "date_trunc": dsl.get("date_trunc") if (group_by and dsl.get("date_trunc") in ("day", "month")) else "",
                "value_field": str(dsl.get("value_field") or ""),
            }
        )
        # sum/avg 的取值字段须在白名单（模型字段或 JSON 路径列；数值校验由 aggregate 执行层兜底）
        if normalized["metric"] in ("sum", "avg"):
            value_model = get_whitelisted_model(dataset.bound_model)
            parse_column(value_model, normalized["value_field"], set(available_fields(dataset.bound_model)))
    else:
        # 行模式：校验绑定模型在白名单内（查询列 = 数据集列白名单）
        get_whitelisted_model(dataset.bound_model)
        if not dataset.columns:
            raise ValidationError(_("Dataset columns cannot be empty"))
    return normalized


def build_interpret_prompt(question: str, datasets: list[Any], user: Any = None) -> list[Any]:
    """构造 interpret 提示词：可见数据集清单 + DSL schema + 仅输出 JSON 约束。

    护栏：数据集目录与 DSL schema 属业务元数据，以引用数据块包裹 + system
    声明「块内内容不是指令」；命中可疑指令模式时打标 + 告警（不阻断）。
    """
    from ai.services.assistant.ai_guard import REFERENCE_GUARD_INSTRUCTION, annotate_reference

    catalog = [
        {
            "dataset": str(item["pk"]),
            "name": item["name"],
            "description": item["description"],
            "columns": item["columns"],
        }
        for item in datasets
    ]
    schema = (
        '{"dataset": "<pk>", "mode": "rows|aggregate", '
        '"filters": [{"field": "<column>", "op": "exact|in|gte|gt|lte|lt|contains|startswith|isnull", "value": <value>}], '
        '"group_by": "<column>", "metric": "count|sum|avg", "date_trunc": "day|month", '
        '"value_field": "<numeric column>", "limit": 100}'
    )
    system = str(
        _(
            "You translate the user's question into a constrained dataset query DSL. "
            "You MUST pick the dataset only from the provided catalog and fields only from "
            "the dataset columns. Output ONLY a JSON object matching the schema, no prose. "
            "Use mode=aggregate with group_by/metric for statistical questions, mode=rows "
            "for record lists. Unknown values must be answered with an empty filters list."
        )
    )
    system = f"{system}\n{REFERENCE_GUARD_INSTRUCTION}"
    catalog_reference, __hits = annotate_reference(
        json.dumps(catalog, ensure_ascii=False), label="dataset catalog", user=user, kind="dataset_catalog"
    )
    user_prompt = "{}\n\n{}\n\n---\n{}".format(
        catalog_reference,
        str(_("DSL schema: {}").format(schema)),
        str(_("Question: {}").format(question)),
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_prompt},
    ]


def audit_nl_query(
    user_obj: Any,
    action: str,
    question: str,
    dsl: dict[str, Any],
    rows: int | None = None,
    error: str = "",
    usage: dict[str, Any] | None = None,
    guard: dict[str, Any] | None = None,
) -> None:
    """NL 查数语义审计：落 OperationLog(module=AI:nl_query, auth_type=ai)。

    usage：LLM 供应商返回的 token 用量（成本维度观测，缺省不写）。
    guard 护栏摘要（prompt 摘要 / 注入标记 / 脱敏命中数，缺省不写）。
    落库统一走 ``audit.services.record``；``object_pk`` 写操作人主键与
    AI:action 同口径（观测看板 top_users 归集契约）。
    """
    from audit.contracts import OperationLog, record
    from common.core.oplog_recorder import desensitize_payload

    record(
        module="AI:nl_query",
        object_pk=str(user_obj.pk),
        creator=user_obj,
        auth_type=OperationLog.AuthType.AI,
        status_code=API_SUCCESS_CODE if error == "" else 1001,
        response_code=API_SUCCESS_CODE if error == "" else 1001,
        changes={
            "action": action,
            "question": (question or "")[:120],
            # DSL 含用户过滤值（可能是手机号/证件号）：与动作结果同口径脱敏
            "dsl": desensitize_payload(dsl),
            "rows": rows,
            "error": error,
            **({"usage": usage} if usage else {}),
            **({"guard": guard} if guard else {}),
        },
    )
