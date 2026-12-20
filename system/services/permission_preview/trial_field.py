#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""权限可视化：字段权限实时试算。"""

from typing import Any

from django.conf import settings
from rest_framework.exceptions import ValidationError

from identity.contracts import UserInfo
from system.models import FieldPermission, Menu, ModelLabelField

from .labels import _model_label
from .queries import _visible_menu_or_error


def _direct_user_field_matrix(user_obj: UserInfo, menu_pk: Any) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """字段权限生效矩阵直查（与 get_user_field_queryset / 只读字段查询同口径）。

    试算需反映「当前配置」；运行时权限束按权限版本签名缓存，授权变更即翻版本，
    直查 DB 可避免同版本下读到尚未刷新的旧束。
    多角色/部门角色的白名单按字段并集合并（运行时同款语义）；只读字段与运行时权限束
    同口径，仅保留在当前生效可见字段并集内（readonly ∩ field）。
    """
    from common.core.permission import role_dept_q

    visible: dict[str, set[str]] = {}
    readonly: dict[str, set[str]] = {}
    q, has_q = role_dept_q(user_obj, "role")
    if not has_q:
        return visible, readonly
    queryset = FieldPermission.objects.filter(q).filter(menu=menu_pk)
    for model_name, field_name in queryset.values_list("field__parent__name", "field__name").distinct():
        if not model_name or not field_name:
            continue
        visible.setdefault(model_name, set()).add(field_name)
    for model_name, field_name in (
        queryset.filter(readonly_field__isnull=False)
        .values_list("readonly_field__parent__name", "readonly_field__name")
        .distinct()
    ):
        if not model_name or not field_name:
            continue
        if field_name in visible.get(model_name, ()):
            readonly.setdefault(model_name, set()).add(field_name)
    return visible, readonly


def _registered_model_fields(model_label: str) -> dict[str, Any]:
    """字段权限注册表（ROLE）里某模型的注册字段 → {name: label}。"""
    node = ModelLabelField.objects.filter(
        field_type=ModelLabelField.FieldChoices.ROLE, parent__isnull=True, name=model_label
    ).first()
    if not node:
        return {}
    return dict(ModelLabelField.objects.filter(parent=node).values_list("name", "label"))


def _validate_draft_fields(fields: Any) -> dict[str, Any]:
    """字段试算草稿校验：模型与字段都必须在字段权限注册表（ROLE）内。

    与字段权限保存路径同口径（白名单只能来自注册表字段），
    保证「试算能过 ⇒ 保存也能过」，不成为绕过校验的后门。
    """
    if not fields:
        return {}
    if not isinstance(fields, dict):
        raise ValidationError("字段试算草稿格式不合法")
    cleaned = {}
    for model_label, names in fields.items():
        node = ModelLabelField.objects.filter(
            field_type=ModelLabelField.FieldChoices.ROLE, parent__isnull=True, name=model_label
        ).first()
        if not node:
            raise ValidationError(f"字段试算草稿含未注册模型：{model_label}")
        if not isinstance(names, (list, tuple, set)):
            raise ValidationError(f"字段试算草稿的字段列表不合法：{model_label}")
        registered = set(_registered_model_fields(model_label))
        picked = {str(name) for name in names if name not in (None, "")}
        invalid = picked - registered
        if invalid:
            raise ValidationError(f"字段试算草稿含未注册字段：{model_label}.{sorted(invalid)[0]}")
        cleaned[model_label] = sorted(picked)
    return cleaned


def _menu_model_labels(menu_obj: Menu) -> dict[str, Any]:
    """菜单关联模型 → 中文名（menu.model 可能指向模型根节点，也可能指向字段节点）。"""
    labels = {}
    for node in menu_obj.model.select_related("parent").all():
        parent = node.parent
        labels[parent.name if parent else node.name] = parent.label if parent else node.label
    return labels


def run_field_trial(user_obj: UserInfo, menu_pk: Any, draft: Any = None) -> dict[str, Any]:
    """字段权限试算：目标用户在某菜单下的生效字段矩阵（只读，不落库）。

    - 生效口径与运行时 get_user_field_queryset 同源（用户角色 ∪ 部门角色，字段并集）；
    - 「未配置白名单 = 字段被裁空」显式标注（configured=False），避免把空矩阵误读成"没限制"；
    - readonly_fields 与预览字段矩阵同口径：readonly ∩ 当前生效可见字段，顺序跟随 fields；
      draft 新增的可见字段只模拟白名单，不产生只读；
    - draft.fields（{model: [field]}）模拟「该菜单新增一份白名单」后的效果：经注册表校验后
      与现有生效字段取并集，draft_fields 标出草稿带来的新增字段。
    """
    if not menu_pk:
        raise ValidationError("字段试算必须指定菜单")
    menu_obj = _visible_menu_or_error(user_obj, menu_pk)

    draft_fields = _validate_draft_fields(draft.get("fields") if isinstance(draft, dict) else None)
    current, current_readonly = _direct_user_field_matrix(user_obj, menu_obj.pk)
    if user_obj.is_superuser:
        bypass_reason = "superuser"
    elif not settings.PERMISSION_FIELD_ENABLED:
        bypass_reason = "disabled"
    else:
        bypass_reason = None

    model_labels = _menu_model_labels(menu_obj)
    for model_label in list(current.keys()) + list(draft_fields.keys()):
        model_labels.setdefault(model_label, _model_label(model_label))

    models = []
    for model_label in sorted(model_labels):
        registered = _registered_model_fields(model_label)
        if bypass_reason:
            visible = set(registered)
        else:
            visible = set(current.get(model_label, set()))
        visible |= set(draft_fields.get(model_label, []))
        ordered = [name for name in registered if name in visible]
        # 注册表外的历史字段（脏数据）也如实展示，便于管理员定位
        ordered += sorted(visible - set(registered))
        readonly = set() if bypass_reason else current_readonly.get(model_label, set())
        models.append(
            {
                "model": model_label,
                "model_label": model_labels[model_label],
                "configured": bool(current.get(model_label)),
                "fields": ordered,
                "field_labels": [registered.get(name, name) for name in ordered],
                "readonly_fields": [name for name in ordered if name in readonly],
                "draft_fields": list(draft_fields.get(model_label, [])),
                "total_fields": len(registered),
                "total_field_labels": [registered[name] for name in registered],
            }
        )

    unconfigured = [item["model_label"] for item in models if not bypass_reason and not item["configured"]]
    if bypass_reason == "superuser":
        note = "目标用户为超级管理员，字段权限旁路（可见全部字段）"
    elif bypass_reason == "disabled":
        note = "字段权限未启用，试算结果为全量字段"
    elif unconfigured:
        note = f"未配置字段白名单的模型（{'、'.join(unconfigured)}）在运行时会裁空所有字段（未配置=默认拒绝）"
    else:
        note = None
    if draft_fields:
        # 草稿与保存路径语义不同：试算把草稿与现状取并集，保存却是整份替换
        # 目标角色白名单——必须显式标注，避免把「收窄」试算误读为保存后结果
        draft_note = "草稿按并集模拟叠加到当前生效字段；保存会整份替换目标角色白名单（收窄需在保存后复核）"
        note = f"{note}；{draft_note}" if note else draft_note
    return {
        "scope": "field",
        "menu": {"pk": str(menu_obj.pk), "title": menu_obj.meta.title if menu_obj.meta else menu_obj.name},
        "enabled": settings.PERMISSION_FIELD_ENABLED,
        "superuser_bypass": user_obj.is_superuser,
        "draft_applied": bool(draft_fields),
        "models": models,
        "note": note,
    }
