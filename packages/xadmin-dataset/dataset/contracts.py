#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""数据分析与动态表单对外契约门面（``dataset.contracts``）。

跨 app 消费方（AI 助手的 NL 查数 / 内置动作、审批流的 dform 回写等）经此
使用数据集执行面与动态表单校验面，避免直接依赖内部 utils/models 结构。
``dataset.services`` 仅保留兼容转发，业务服务模块后续落在 ``dataset/services/`` 下。
"""

from typing import Any

from dataset.utils.columns import parse_column
from dataset.utils.dataset import (
    ALLOWED_METRICS,
    ALLOWED_OPS,
    ROW_LIMIT_CAP,
    aggregate_dataset,
    available_fields,
    build_queryset,
    execute_dataset,
    filter_layout_for_user,
    get_whitelisted_model,
    visible_dataset_queryset,
)
from dataset.utils.dform import validate_submission_data

__all__ = [
    "ALLOWED_METRICS",
    "ALLOWED_OPS",
    "ROW_LIMIT_CAP",
    "aggregate_dataset",
    "available_fields",
    "build_queryset",
    "execute_dataset",
    "filter_layout_for_user",
    "get_whitelisted_model",
    "parse_column",
    "validate_submission_data",
    "visible_dataset_queryset",
]

# 惰性再导出表：模型类（供跨 app 惰性消费，属性访问时才加载）
_LAZY_EXPORTS = {
    "Dataset": "dataset.models.dataset",
    "Dashboard": "dataset.models.dataset",
    "Screen": "dataset.models.dataset",
    "Report": "dataset.models.dataset",
    "DynamicForm": "dataset.models.dform",
    "DynamicFormSubmission": "dataset.models.dform",
}


def __getattr__(name: Any) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        value = getattr(import_module(module_path), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
