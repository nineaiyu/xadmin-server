#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据集字段面：模型 / 字段白名单、设计器元数据与浏览者字段权限。

安全边界（保存与执行双侧校验，禁原生 SQL）：
- 模型白名单 = ModelLabelField DATA 根节点（与数据权限编辑器同源）；
- 字段白名单 = 对应模型的 DATA 子节点；过滤字段/排序字段/聚合字段同样受限；
- 输出列叠加浏览者字段权限白名单（``viewer_visible_fields``）。

本模块是本域白名单与会话级字段权限的唯一来源，校验（``dataset_validation``）、
查询构建与可见域（``dataset``）均从此处取用。
"""

from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from dataset.utils.columns import json_fields_of_bound_model, parse_column
from dataset.utils.memo import request_memo

NUMERIC_FIELD_CLASSES = ("IntegerField", "BigIntegerField", "SmallIntegerField", "FloatField", "DecimalField")

# 设计器元数据短缓存（meta 端点）：载荷只读 ModelLabelField 与模型内省，与请求用户
# 无关；一次下发全部白名单模型的字段面回表成本高。白名单仅随管理端字段同步/编辑
# 变化（低频），滞后至多一个 TTL；需立即生效可 cache.delete(DATASET_META_CACHE_KEY)
# 或迭代键内版本号（v1 → v2）换 key。
DATASET_META_CACHE_KEY = "dataset:designer_meta:v1"
DATASET_META_CACHE_TTL = 60


def designer_meta_payload() -> dict[str, Any]:
    """设计器元数据载荷：模型白名单 / 逐模型字段清单 / JSON 路径根字段（短 TTL 缓存）。"""
    from django.core.cache import cache

    def _load() -> dict[str, Any]:
        models = available_models()
        return {
            "models": models,
            "fields": {name: available_fields(name) for name in models},
            "json_fields": {name: json_fields_of_bound_model(name) for name in models},
        }

    payload: dict[str, Any] = cache.get_or_set(DATASET_META_CACHE_KEY, _load, DATASET_META_CACHE_TTL)
    return payload


def available_models() -> list[Any]:
    """模型白名单：ModelLabelField DATA 根节点（label_lower 列表）。

    ``*`` 是元数据同步的占位根（All tables），不是真实模型：设计器选择它会
    必然保存失败，因此在白名单入口直接排除。
    """
    from system.models import ModelLabelField

    def _load() -> Any:
        return tuple(
            ModelLabelField.objects.filter(field_type=ModelLabelField.FieldChoices.DATA, parent__isnull=True)
            .exclude(name="*")
            .values_list("name", flat=True)
        )

    return list(request_memo("available_models", _load))


def available_fields(bound_model: str) -> list[Any]:
    """模型字段白名单：该模型 DATA 节点的子节点字段名（排除 ``*`` 占位子节点）。"""
    from system.models import ModelLabelField

    def _load() -> Any:
        return tuple(
            ModelLabelField.objects.filter(field_type=ModelLabelField.FieldChoices.DATA, parent__name=bound_model)
            .exclude(name="*")
            .values_list("name", flat=True)
        )

    return list(request_memo(("available_fields", bound_model), _load))


def get_whitelisted_model(bound_model: str) -> Any:
    """白名单校验 + 取模型类；越权模型 raise ValidationError。"""
    if bound_model not in available_models():
        raise ValidationError(_("Model {} is not available for datasets").format(bound_model))
    try:
        return apps.get_model(*bound_model.split(".", 1))
    except (LookupError, ValueError) as exc:
        raise ValidationError(_("Model {} is not available for datasets").format(bound_model)) from exc


def viewer_visible_fields(bound_model: str, user_obj: Any, strict: bool = False) -> Any:
    """浏览者对 bound_model 的字段权限白名单。

    角色解析与 `common.core.permission.get_user_field_queryset` 同口径
    （用户直挂角色 + 部门挂角色，均要求角色启用）；字段权限配置本身跨菜单取并集——
    数据集执行无菜单上下文，逐菜单裁剪在此无意义。

    返回值语义：
    - 超管：``None``（不裁剪）；
    - 角色有字段权限配置：``set`` 白名单（执行/聚合列与其求交集）；
    - 角色无任何配置：``strict=True`` 返回空集（fail-closed），否则 ``None``（inherit）。

    数据集按 ``field_permission_mode`` 选择 strict：新建/切换为共享数据集默认 strict，
    个人数据集与存量共享数据集保持 inherit，避免直接打空仪表盘。

    结果按请求级 memo 缓存（键含用户 pk 与 strict）：同请求多卡片同屏只查一次。
    """

    def _load() -> Any:
        from common.core.permission import role_dept_q
        from system.models import FieldPermission

        if getattr(user_obj, "is_superuser", False):
            return None
        conditions, has_role = role_dept_q(user_obj, "role")
        if not has_role:
            return frozenset() if strict else None
        fields = set(
            FieldPermission.objects.filter(conditions)
            .filter(field__parent__name=bound_model)
            .values_list("field__name", flat=True)
            .distinct()
        )
        if fields:
            return frozenset(fields)
        return frozenset() if strict else None

    cached = request_memo(("viewer_visible_fields", bound_model, getattr(user_obj, "pk", None), strict), _load)
    return set(cached) if cached is not None else None


def numeric_columns_of(dataset: Any) -> list[Any]:
    """数据集列中的数值字段（sum/avg 聚合候选）：供前端 value_field 选择器使用。

    含 JSON 路径列（``data.amount|number`` 的类型标注即候选）；历史列在模型演进后
    可能失配（字段被删/改名）：逐列静默跳过，不阻断列表读取。
    """
    try:
        model = apps.get_model(*str(dataset.bound_model or "").split(".", 1))
    except (LookupError, ValueError):
        return []
    if model is None:
        return []
    numeric = []
    for field in dataset.columns or []:
        try:
            spec = parse_column(model, field)
        except ValidationError:  # 非法声明 / 历史列失配 → 不影响其余列
            continue
        if spec.is_json:
            if spec.value_type == "number":
                numeric.append(spec.raw)
            continue
        try:
            model_field = model._meta.get_field(spec.raw)
        except Exception:  # noqa: BLE001 历史列失配 → 不影响其余列
            continue
        if model_field.__class__.__name__ in NUMERIC_FIELD_CLASSES:
            numeric.append(spec.raw)
    return numeric
