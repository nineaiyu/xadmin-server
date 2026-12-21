#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""数据脱敏规则加载与缓存失效（规则模型归 datamask 包）。

- get_mask_rules(model_label) 返回按 sort 升序的活动规则（roles 展开为 pk 列表），
  缓存由 DataMaskRule post_save/post_delete/m2m_changed 信号失效；
- custom 规则的存量脏 pattern 在加载时降级为分段掩码（fail-closed）。
"""

from __future__ import annotations

from typing import Any

from django.core.cache import cache

from audit.contracts import custom_pattern_error
from common.utils import get_logger
from datamask.models import DataMaskRule

logger = get_logger(__name__)

MASK_CACHE_PREFIX = "data_mask_"
MASK_CACHE_TIMEOUT = 300


def _degraded_output_rule(item: dict[str, Any]) -> dict[str, Any]:
    """输出侧 fail-closed：存量非法 / 空 pattern 的 custom 规则降级为分段掩码。"""
    if item["mask_type"] != "custom":
        return item
    if item["pattern"] and custom_pattern_error(item["pattern"]) is None:
        return item
    logger.warning("unsafe mask pattern degraded to segment mask: %r", item["pattern"])
    return {**item, "mask_type": "name"}


def get_mask_rules(model_label: str) -> list[dict[str, Any]]:
    """取某模型的活动脱敏规则（按 sort 升序），5 分钟缓存。"""

    def _load() -> list[dict[str, Any]]:
        queryset = DataMaskRule.objects.filter(model=model_label, is_active=True).order_by("sort", "created_time")
        return [
            _degraded_output_rule(
                {
                    "field": rule.field,
                    "mask_type": rule.mask_type,
                    "keep_head": rule.keep_head,
                    "keep_tail": rule.keep_tail,
                    "mask_char": rule.mask_char,
                    "pattern": rule.pattern,
                    "roles": [pk for pk in rule.roles.values_list("pk", flat=True)],
                }
            )
            for rule in queryset
        ]

    rules: list[dict[str, Any]] = cache.get_or_set(f"{MASK_CACHE_PREFIX}{model_label}", _load, MASK_CACHE_TIMEOUT)
    return rules


def invalid_mask_cache(model_label: str | None = None) -> None:
    """失效脱敏缓存；model_label 缺省时清全部（规则批量变更场景）。"""
    if model_label:
        cache.delete(f"{MASK_CACHE_PREFIX}{model_label}")
        return
    models_list = list(DataMaskRule.objects.values_list("model", flat=True))
    if models_list:
        cache.delete_many([f"{MASK_CACHE_PREFIX}{item}" for item in models_list])
