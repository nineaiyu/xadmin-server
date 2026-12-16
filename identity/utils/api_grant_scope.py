#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""应用级资源授权：模型 × 动作 × 字段 × 行四级的**纯判定**逻辑。

本模块只做判定，不碰请求对象、缓存与菜单解析（那些在
``identity.utils.api_grant``）：入参是已生效的授权规则与解析好的模型标签 / 动作段，
出参是覆盖规则列表、字段白名单与行级 ``Q``。口径只收敛不提权：

- 白名单模式下（存在规则）模型必须被某条规则覆盖（``model`` 精确或 ``*``），
  且请求命中菜单权限点的动作段必须在覆盖规则的 ``actions`` 内（或 ``*``）；
- 字段级：覆盖规则 ``fields`` 为空 = 该模型不限字段，非空则取并集为白名单；
- 行级：``row_filter`` 编译为 ``Q``，无有效规则返回 None（不变），编译成 DENY 时
  用 ``pk__isnull=True`` 全拒——坏规则一律 fail-closed。

判定结果由 ``identity.utils.api_grant`` 的挂载点消费（权限层 / 过滤后端 / 序列化层）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from django.db.models import Q

from common.core.data_scope import ScopeResult, compile_grant
from identity.utils.api_grant_catalog import ANY


def match_grants(grants: Any, model_label: Any, action: Any) -> Any:
    """覆盖（模型 × 动作）的规则列表；白名单模式下为空 = 拒绝。"""
    matched = []
    for grant in grants:
        if grant.model != ANY and grant.model != model_label:
            continue
        actions = grant.actions or []
        if ANY not in actions and (not action or action not in actions):
            continue
        matched.append(grant)
    return matched


def grant_field_allowlist(matched: Any, model_label: Any) -> Any:
    """字段级收敛白名单：None = 不限；set = 允许字段（精确模型规则并集）。

    任一覆盖规则 ``fields`` 为空即视为「该模型不限字段」；``*`` 规则的 fields
    在保存校验时强制为空（模型通配时字段语义不成立），此处直接跳过。
    """
    allowed = set()
    for grant in matched:
        if grant.model != model_label:
            continue
        fields = [str(item) for item in (grant.fields or []) if item]
        if not fields:
            return None
        allowed.update(fields)
    return allowed or None


def grant_row_filter(matched: Any, model: Any, user: Any) -> Any:
    """行级收敛：编译为 ``Q``（None = 不限）；无有效规则时 fail-closed 全拒。

    复用 DataPermission 的规则编译器（``data_scope.compile_grant``）：规则的
    ``table`` 由规则所在授权强制注入为当前模型，规则坏值编译为 DENY_ALL 即全拒。
    """
    rules = []
    for grant in matched:
        for rule in grant.row_filter or []:
            if isinstance(rule, dict):
                item = dict(rule)
                item["table"] = model._meta.label_lower
                rules.append(item)
    if not rules:
        return None
    from system.contracts import ModeTypeAbstract

    dp = SimpleNamespace(rules=rules, mode_type=ModeTypeAbstract.ModeChoices.OR)
    result = compile_grant(dp, model, user)
    if result is None:
        return None
    if result.kind == ScopeResult.KIND_ALLOW:
        return None
    if result.kind == ScopeResult.KIND_DENY:
        return Q(pk__isnull=True)
    return result.q
