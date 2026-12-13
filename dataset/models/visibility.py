#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""分析域共享可见性枚举与判定（数据集 / 大屏 / 模板共用，避免模型模块循环 import）。

可见性口径单源：``personal`` 仅创建者、``shared`` 全员；超管直通。查询集与对象级
判定都在此实现，REST 列表、WS 推送准入、AI 查数可见域统一复用，避免多处拷贝后漂移。
"""

from typing import Any

from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _


class Visibility(models.TextChoices):
    PERSONAL = "personal", _("Personal")
    SHARED = "shared", _("Shared")


def supports_visibility(model: Any, *, visibility_field: str = "visibility") -> bool:
    """模型是否具备可见性维度（缺字段时按「不收敛」处理）。"""
    try:
        model._meta.get_field(visibility_field)
    except (FieldError, FieldDoesNotExist):
        return False
    return True


def visible_queryset(queryset: Any, user_obj: Any, *, visibility_field: str = "visibility") -> Any:
    """按可见性收敛查询集：超管 / 无 visibility 字段的模型直通；匿名仅 shared。"""
    if not supports_visibility(queryset.model, visibility_field=visibility_field):
        return queryset
    if getattr(user_obj, "is_superuser", False):
        return queryset
    shared = Q(**{visibility_field: Visibility.SHARED})
    if user_obj is None:
        return queryset.filter(shared)
    return queryset.filter(shared | Q(creator=user_obj))


def visible_instance(obj: Any, user_obj: Any, *, visibility_field: str = "visibility") -> bool:
    """对象级可见性判定（与 :func:`visible_queryset` 同口径，供 WS 准入等无查询集场景）。"""
    if obj is None:
        return False
    if getattr(user_obj, "is_superuser", False):
        return True
    if getattr(obj, visibility_field, None) == Visibility.SHARED:
        return True
    if user_obj is None:
        return False
    return getattr(obj, "creator_id", None) == getattr(user_obj, "pk", None)
