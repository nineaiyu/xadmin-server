#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""输出侧脱敏统一入口：豁免判定 + 规则加载 + 逐字段掩码（唯一实现）。

消费方（口径必须一致，不能再各写一份）：

- ``BaseModelSerializer.to_representation``：列表/详情/导出主链路；
- ``BasePrimaryKeyRelatedField.to_representation``：关联字段 attrs 输出——
  嵌套输出同样受目标模型规则约束（历史实现只掩码主链路，嵌套 attrs 靠"恰好无
  敏感字段"侥幸通过，后续给关联 attrs 加字段即静默绕过）；
- ``system.search``：全局搜索分组输出（同款"声明式字段不掩码"风险面）；
- ``dataset`` 执行链：数据集 execute/aggregate 的 ORM ``values()`` 直出（不经
  序列化器），REST / 定时报表 / 仪表盘与大屏 WS 共用同一挂点。

豁免口径与字段权限同源：超管 / 显式 ``ignore_field_permission`` / 原文通道
（``?mask=false`` 且对当前地址有更新权限，放行时按请求留一条审计日志）。
"""

from typing import Any

from common.contracts import (
    apply_mask as apply_mask,
)
from common.contracts import (
    get_mask_rules as get_mask_rules,
)
from common.contracts import (
    record_original_channel_access,
)
from common.utils import get_logger

logger = get_logger(__name__)


def mask_exempt(request: Any, user: Any, model: Any = None, ignore_field_permission: bool = False) -> bool:
    """脱敏豁免判定（与 get_allow_fields 同口径）：超管 / 显式豁免 / 原文通道。

    原文通道 = 显式 ``?mask=false`` 且当前用户对该菜单有更新权限。编辑弹窗依赖
    列表行数据，若拿不到原文则会把掩码值回写（to_internal_value 另有兜底守护）；
    仅有更新权限的用户才被放行，只读用户的列表/详情/导出仍按规则掩码。
    放行的原文访问会记一条审计日志（每个请求一次，含模型标识）。
    """
    if user is not None and getattr(user, "is_superuser", False):
        return True
    if ignore_field_permission or getattr(request, "ignore_field_permission", False):
        return True
    if user is None:
        return False
    if request is None:  # 无请求上下文（后台任务/搜索等）不享受原文通道
        return False
    params = getattr(request, "query_params", None) or getattr(request, "GET", None)
    if not params:
        return False
    if str(params.get("mask", "")).lower() not in ("false", "0", "no"):
        return False
    cached = getattr(request, "_mask_original_allowed", None)
    if cached is None:
        # 惰性 import：common 层不引 system 视图层（跨 app 门禁许可函数内惰性 import）
        from common.core.permission import user_can_update_menu

        # 按请求地址判定「对该资源的更新权限」（GET/PUT/PATCH 是三条不同菜单，
        # 按菜单主键比对会让 GET 详情请求永远拿不到放行）
        cached = user_can_update_menu(user, getattr(request, "path_info", None) or getattr(request, "path", "") or "")
        try:
            request._mask_original_allowed = cached
        except AttributeError:  # 只读请求对象兜底
            pass
    if cached:
        # 审计内部按请求去重，列表逐行调用也只记一次
        record_original_channel_access(request, user, model._meta.label_lower if model is not None else None)
    return cached


def mask_role_pks(request: Any, user: Any) -> set[Any]:
    """当前用户生效角色 pk 集合（直挂 ∪ 部门挂角色；按请求缓存，避免列表逐行 N+1）。"""
    if user is None or not hasattr(user, "roles"):
        return set()
    cached: set[Any] | None = getattr(request, "_mask_role_pks", None) if request is not None else None
    if cached is not None:
        return cached
    from common.core.roles import user_role_pks

    role_pks = user_role_pks(user)
    if request is not None:
        try:
            request._mask_role_pks = role_pks
        except AttributeError:  # 只读请求对象兜底
            pass
    return role_pks


def apply_related_output_mask(field: Any, data: Any, value: Any) -> Any:
    """关联字段（``BasePrimaryKeyRelatedField.attrs``）输出掩码的唯一实现。

    请求上下文缺失（celery 内序列化等）时原样返回；豁免口径与主链路一致——
    字段自身 / 根序列化器链上的 ``ignore_field_permission`` / 请求级豁免统一由
    ``mask_exempt`` 判定。字段类只负责懒加载 request 并在拼 label 之前调用本函数。
    """
    request = getattr(field, "request", None)
    user = getattr(request, "user", None) if request is not None else None
    if user is None:
        return data
    ignore = bool(getattr(field, "ignore_field_permission", False))
    node = getattr(field, "parent", None)
    while node is not None and not ignore:
        ignore = bool(getattr(node, "ignore_field_permission", False))
        node = getattr(node, "parent", None)
    return apply_output_mask(data, request, user, value._meta.model, ignore)


def field_source_map(fields: Any) -> dict[str, tuple[str, ...]]:
    """序列化器字段名 → DRF ``source`` 属性链（``source_attrs`` 口径）。

    ``source`` 让输出键与模型属性解耦（``mobile = CharField(source="phone")``、
    ``contact = CharField(source="profile.phone")``）：脱敏规则按模型字段声明，
    匹配前必须把输出键还原成裸字段名，否则字段一改名规则即静默失效（原值下发）。
    """
    source_map: dict[str, tuple[str, ...]] = {}
    for name, field in (fields or {}).items():
        attrs = tuple(getattr(field, "source_attrs", ()) or ())
        if attrs:
            source_map[name] = attrs
    return source_map


def field_rule_matches(rule_field: Any, output_key: Any, source_attrs: Any = ()) -> bool:
    """脱敏规则字段名是否命中输出键：直名 / 点号路径 / ``source`` 裸字段名。

    ``source_attrs`` 为 DRF 的 ``source`` 属性链：首段是模型上的裸字段名
    （``a.b`` 取 ``a``），整串是规则里可能声明的点号路径（``a.b``）。
    输出侧（``apply_output_mask``）与写入侧（掩码回写守护）共用本判定。
    """
    if rule_field == output_key:
        return True
    attrs = tuple(source_attrs or ())
    if not attrs:
        return False
    return rule_field in (attrs[0], ".".join(attrs))


def _mask_targets(data: dict[str, Any], field_name: str, source_map: Any = None) -> list[str]:
    """规则字段名 → 待掩码的所有输出键：直名 / JSON 路径（``data.phone``）/ ``source`` 别名。

    JSON 路径列由数据集按列声明直出，规则挂在根 JSON 字段上，逐个子路径套用同一规则；
    ``source_map`` 分支处理改名与点号 source。同一模型字段可能同时以原名与改名输出
    （``phone`` + ``mobile``），因此三类命中是并集而不是「先命中先返回」。
    """
    targets = []
    if field_name in data:
        targets.append(field_name)
    prefix = f"{field_name}."
    targets.extend(key for key in data if key.startswith(prefix))
    alias = [
        key
        for key, attrs in (source_map or {}).items()
        if key in data and key not in targets and field_rule_matches(field_name, key, attrs)
    ]
    targets.extend(alias)
    return targets


def masked_fields_for(model: Any, request: Any, user: Any, ignore_field_permission: bool = False) -> set[str]:
    """当前用户在该模型上实际生效的掩码字段集合（豁免 / 无规则 → 空集）。

    与 ``apply_output_mask`` 同口径（同一豁免判定、同一角色交集规则、同字段
    sort 小者优先）。供「不能逐字段掩码、只能整体拒绝」的消费面使用——例如
    数据集对已掩码字段做 sum/avg 聚合，聚合结果无法掩码，必须 fail-closed。
    """
    if model is None or user is None:
        return set()
    if mask_exempt(request, user, model, ignore_field_permission=ignore_field_permission):
        return set()
    rules = get_mask_rules(model._meta.label_lower)
    if not rules:
        return set()
    role_pks = mask_role_pks(request, user)
    fields: set[str] = set()
    for rule in rules:
        field_name = rule["field"]
        if field_name in fields:
            continue
        if rule["roles"] and not bool(role_pks & set(rule["roles"])):
            continue
        fields.add(field_name)
    return fields


def apply_output_mask(
    data: Any,
    request: Any,
    user: Any,
    model: Any,
    ignore_field_permission: bool = False,
    source_map: Any = None,
) -> Any:
    """按 model 的脱敏规则对输出字典逐字段掩码；豁免 / 无规则 / 非字典时原样返回。

    规则按 sort 升序加载；同字段「sort 小者优先」——首个命中（字段匹配 + 角色匹配）
    的规则生效，其后该字段规则跳过；不同字段互不干扰。就地修改并返回入参字典。
    键为 JSON 路径（``data.phone``，数据集列直出形态）时，按根字段规则逐项掩码。
    ``source_map``（``field_source_map(fields)``）把序列化器字段名还原成裸字段名，
    覆盖字段改名与点号 source；数据集 / 搜索等按模型字段直出的消费面不传。
    """
    if not isinstance(data, dict) or not data or model is None or user is None:
        return data
    if mask_exempt(request, user, model, ignore_field_permission=ignore_field_permission):
        return data
    rules = get_mask_rules(model._meta.label_lower)
    if not rules:
        return data
    role_pks = mask_role_pks(request, user)
    masked_fields = set()
    for rule in rules:
        field_name = rule["field"]
        if field_name in masked_fields:
            continue
        if rule["roles"] and not bool(role_pks & set(rule["roles"])):
            continue
        targets = _mask_targets(data, field_name, source_map)
        for key in targets:
            data[key] = apply_mask(data[key], rule)
        if targets:
            masked_fields.add(field_name)
    return data
