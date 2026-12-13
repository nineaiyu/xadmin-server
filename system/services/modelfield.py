#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : modelfield
# author : ly_13
# date : 10/24/2024
from typing import Any

from django.apps import apps
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.translation import activate, get_language
from django.utils.translation import gettext_lazy as _

from common.core.models import DbAuditModel
from common.core.serializers import BaseModelSerializer
from common.utils import get_logger
from system.models import ModelLabelField

logger = get_logger(__name__)


def _prune_stale(field_type: Any, kept_pks: Any, enabled: Any, skip_models: set[str] | None = None) -> Any:
    """删除本轮未采集到的同类型行（陈旧字段/模型）。

    **不依赖 updated_time**：种子 loaddata 写入的行 updated_time 为 NULL，
    旧的 `updated_time__lt=now` 清理对这批行恒不成立（NULL 不参与比较），
    导致被删字段长期残留（2026-09 调研：1298 行中 647 行为 NULL）。
    `enabled` 为假（本轮未采集到任何数据）时不做清理，避免误删全表。
    """
    if not enabled:
        return 0
    stale = ModelLabelField.objects.filter(field_type=field_type).exclude(pk__in=kept_pks)
    if skip_models:
        # 采集失败的序列化器所属模型：本轮 kept 不含它们，不能当成陈旧行删除
        # （删除会级联清空字段白名单/菜单模型绑定且不可恢复）
        roots = ModelLabelField.objects.filter(field_type=field_type, parent=None, name__in=skip_models).values_list(
            "pk", flat=True
        )
        stale = stale.exclude(Q(parent_id__in=roots) | Q(pk__in=roots))
    count = stale.count()
    if count:
        stale.delete()
    return count


def get_sub_serializer_fields() -> Any:
    """按序列化器定义重建 ROLE 字段树（角色页字段权限勾选的数据源）。

    - 单个序列化器实例化异常只跳过并记录（不再中断整个同步）；
    - 清理口径改用「本轮采集 pk 集合的反向差集」（NULL 安全）。
    """
    original_language = get_language()
    activate(settings.LANGUAGE_CODE)
    try:
        cls_list = []

        def get_all_subclass(base_cls: Any) -> None:
            if base_cls.__subclasses__():
                for cls in base_cls.__subclasses__():
                    cls_list.append(cls)
                    get_all_subclass(cls)

        get_all_subclass(BaseModelSerializer)

        field_type = ModelLabelField.FieldChoices.ROLE
        kept, processed, failed = set(), 0, []
        failed_models: set[str] = set()
        for cls in cls_list:
            try:
                instance = cls(ignore_field_permission=True)
            except Exception as e:  # noqa: BLE001 单个坏序列化器不阻断全量同步
                failed.append(cls.__name__)
                model = getattr(getattr(cls, "Meta", None), "model", None)
                if model is not None:
                    failed_models.add(model._meta.label_lower)
                logger.warning(f"skip serializer {cls.__name__} in field sync: {e}")
                continue
            model = getattr(getattr(instance, "Meta", None), "model", None)
            if not model:
                continue
            processed += 1
            obj, _created = ModelLabelField.objects.update_or_create(
                name=model._meta.label_lower,
                field_type=field_type,
                parent=None,
                defaults={"label": model._meta.verbose_name},
            )
            kept.add(obj.pk)
            for name, field in instance.fields.items():
                _obj, _created = ModelLabelField.objects.update_or_create(
                    name=name, parent=obj, field_type=field_type, defaults={"label": field.label}
                )
                kept.add(_obj.pk)

        deleted = _prune_stale(field_type, kept, enabled=processed > 0, skip_models=failed_models)
        logger.info(f"sync role field tree done. kept:{len(kept)} deleted:{deleted} failed:{failed}")
        return {"kept": len(kept), "deleted": deleted, "failed_serializers": failed}
    finally:
        # 语言上下文是线程级的：不恢复就污染调用方（管理命令后续输出、同进程请求）
        activate(original_language)


def get_app_model_fields() -> Any:
    """按 PERMISSION_DATA_AUTH_APPS 重建「模型/字段」数据权限树（NULL 安全清理）。"""
    field_type = ModelLabelField.FieldChoices.DATA
    kept = set()
    root, _created = ModelLabelField.objects.update_or_create(
        name="*", field_type=field_type, parent=None, defaults={"label": _("All tables")}
    )
    kept.add(root.pk)
    all_fields, _created = ModelLabelField.objects.update_or_create(
        name="*", field_type=field_type, parent=root, defaults={"label": _("All fields")}
    )
    kept.add(all_fields.pk)

    for field in DbAuditModel._meta.fields:
        _obj, _created = ModelLabelField.objects.update_or_create(
            name=field.name,
            field_type=field_type,
            parent=root,
            defaults={"label": getattr(field, "verbose_name", field.name)},
        )
        kept.add(_obj.pk)

    processed = 0
    failed_models: set[Any] = set()
    for app_name, app in apps.app_configs.items():
        if app_name not in settings.PERMISSION_DATA_AUTH_APPS:
            continue

        for model in app.models.values():
            # 虚拟 model 判断：不包含 Meta 的模型是系统生成的第三方模型（含 relationship）
            if not hasattr(model, "Meta"):
                continue
            processed += 1
            model_key = f"{app_name}.{model._meta.model_name}"
            try:
                obj, _created = ModelLabelField.objects.update_or_create(
                    name=model_key,
                    field_type=field_type,
                    parent=None,
                    defaults={"label": model._meta.verbose_name},
                )
                kept.add(obj.pk)
                for field in model._meta.fields + model._meta.many_to_many:
                    _obj, _created = ModelLabelField.objects.update_or_create(
                        name=field.name, parent=obj, field_type=field_type, defaults={"label": field.verbose_name}
                    )
                    kept.add(_obj.pk)
            except Exception:  # noqa: BLE001 单模型字段树失败不阻断其余模型，且不误删其既有节点
                failed_models.add(model_key)
                logger.warning("sync model field tree failed: %s", model_key, exc_info=True)

    deleted = _prune_stale(field_type, kept, enabled=processed > 0, skip_models=failed_models)
    logger.info(f"sync data field tree done. kept:{len(kept)} deleted:{deleted} models:{processed}")
    return {"kept": len(kept), "deleted": deleted, "models": processed}


def _warmup_urlconf() -> None:
    """预热 URLconf，确保各 app 的 views/serializers 模块已导入。

    ``get_sub_serializer_fields`` 依赖 ``BaseModelSerializer.__subclasses__()``：管理命令
    环境下 views 模块默认不加载，能收集到的序列化器子类远少于运行期（实测 36 vs 765 条），
    ROLE 字段树会大面积缺项——角色页无法为这些字段配置权限白名单，且种子回写会把缺项固化。
    预热失败不阻断（URLconf 异常时保持原行为）。
    """
    try:
        from django.urls import get_resolver

        # 访问 url_patterns 触发 URLconf 解析（include 是惰性导入，仅 import 模块不够）
        _ = get_resolver().url_patterns
    except Exception:  # noqa: BLE001 URLconf 不可用时降级
        logger.warning("urlconf warm-up failed, role field tree may be incomplete", exc_info=True)


@transaction.atomic  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def sync_model_field() -> Any:
    """同步模型字段数据到数据库（角色字段树 + 数据权限字段树）。

    返回同步摘要（新增语义按 kept 计），供管理命令 / 接口回显：
    ``{"data": {...}, "role": {...}}``
    """
    original_language = get_language()
    activate(settings.LANGUAGE_CODE)
    try:
        _warmup_urlconf()
        data = get_app_model_fields()
        role = get_sub_serializer_fields()
        return {"data": data, "role": role}
    finally:
        # 同步期间切换了语言（字段文案随站点默认语言落库），结束后恢复调用方上下文
        activate(original_language)


def model_field_known(model: str, field: str) -> bool:
    """字段注册表已同步时校验 model.field 是否存在；尚未同步时放行。"""
    model_node = ModelLabelField.objects.filter(
        name=model, parent=None, field_type=ModelLabelField.FieldChoices.ROLE
    ).first()
    # 反向外键未声明 related_name：默认名为 <model>_set（历史实现误用 children，
    # 已同步字段树的环境下创建脱敏规则直接 500）
    if not model_node or not model_node.modellabelfield_set.exists():
        return True
    return bool(model_node.modellabelfield_set.filter(name=field).exists())


def get_field_lookup_info(fields: Any) -> Any:
    field_info = {
        "exact": _("Exact match, the field value must be exactly the same as the given value."),
        "iexact": _("Case-insensitive exact match."),
        "contains": _("The field value must contain the given substring (case-sensitive)."),
        "icontains": _(
            "Case-insensitive containment, the field value must contain the given substring (case-insensitive)."
        ),
        "in": _("The field value must be within the given list, tuple, or queryset."),
        "ne": _("Not equal to, the field value must differ from the given value."),
        "gt": _("Greater than, the field value must be greater than the given value."),
        "gte": _("Greater than or equal to, the field value must be greater than or equal to the given value."),
        "lt": _("Less than, the field value must be less than the given value."),
        "lte": _("Less than or equal to, the field value must be less than or equal to the given value."),
        "startswith": _("The field value must start with the given string (case-sensitive)."),
        "istartswith": _(
            "Case-insensitive start with, the field value must start with the given string (case-insensitive)."
        ),
        "endswith": _("The field value must end with the given string (case-sensitive)."),
        "iendswith": _("Case-insensitive end with, the field value must end with the given string (case-insensitive)."),
        "range": _("Within a range, the field value must be between the two given values (inclusive)."),
        "date": _("Filters only the date part (ignores the time part)."),
        "year": _("Filters by year."),
        "iso_year": _("Filters by ISO year (may not be the same as the Gregorian year)."),
        "month": _("Filters by month."),
        "day": _("Filters by day of the month."),
        "week": _("Filters by week number of the year."),
        "week_day": _("Filters by a specific day of the week (1 = Monday, 7 = Sunday)."),
        "iso_week_day": _("Filters by a specific day of the ISO week (1 = Monday, 7 = Sunday)."),
        "quarter": _("Filters by quarter (1, 2, 3, 4)."),
        "time": _("Filters only the time part (ignores the date part)."),
        "hour": _("Filters by hour."),
        "minute": _("Filters by minute."),
        "second": _("Filters by second."),
        "isnull": _("Checks if the field value is NULL, can be set to True or False."),
        "regex": _("The field value must match the given regular expression (case-sensitive)."),
        "iregex": _("The field value must match the given regular expression (case-insensitive)."),
        "contained_by": _(
            "The field value must be a subset of the given value, typically used with array or JSON fields."
        ),
        "has_any_keys": _(
            "The field value must contain at least one of the given keys, typically used with JSON fields."
        ),
        "has_keys": _("The field value must contain all the given keys, typically used with JSON fields."),
        "has_key": _("The field value must contain the given single key, typically used with JSON fields."),
        # 框架自定义匹配符（不在 Django class lookups 里，见 packages/xadmin-common/common/core/data_scope.SPECIAL_MATCHES）
        "m2m": _("Many-to-many: the field contains any of the given values."),
        "m2m_all": _("Many-to-many: the field contains all of the given values."),
        "ip_in": _("IP address is inside the given network / range, * means no restriction."),
    }
    return [{"value": field, "label": field_info.get(field, field)} for field in fields]


def get_field_meta(field: Any) -> dict[str, Any]:
    """字段形态元数据（配置页做控件适配与兼容性提示，不参与读侧编译）。

    - internal_type：Django 字段内部类型（CharField / DateTimeField / ForeignKey ...）
    - related_model：关系字段目标模型（label_lower），非关系字段为 None
    - multiple：是否多值字段（多对多 / 反向一对多）
    - null / verbose_name：可空提示与展示名
    """
    related_model = None
    if getattr(field, "is_relation", False):
        model = getattr(field, "related_model", None)
        related_model = model._meta.label_lower if model is not None else None
    return {
        "internal_type": field.get_internal_type(),
        "related_model": related_model,
        "multiple": bool(getattr(field, "many_to_many", False) or getattr(field, "one_to_many", False)),
        "null": bool(getattr(field, "null", False)),
        "verbose_name": str(getattr(field, "verbose_name", "") or ""),
    }


def get_extra_field_lookups(field: Any) -> list[Any]:
    """按字段类型返回框架自定义匹配符（与 data_scope.SPECIAL_MATCHES 同源）。

    只对适用字段暴露，避免在 CharField 等字段的 match 下拉里出现 m2m_all/ip_in 造成误导。
    """
    from common.core.data_scope import SPECIAL_MATCHES

    extras: list[str] = []
    if getattr(field, "many_to_many", False):
        extras.extend(("m2m", "m2m_all"))
    if field.get_internal_type() == "GenericIPAddressField":
        extras.append("ip_in")
    return [item for item in extras if item in SPECIAL_MATCHES]
