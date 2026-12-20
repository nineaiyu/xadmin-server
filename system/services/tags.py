#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""通用标签中心：白名单资源解析 + 打标读写 + 列表过滤。

- 白名单：``system.models.tag.TAGGABLE_MODELS``（"app_label.model" 小写 → 展示名）；
- 读写形态：``TaggedItem`` 通过 ``content_type + object_id`` 关联目标对象，
  目标模型侧 ``GenericRelation`` 支持 ``prefetch_related("tagged_items__tag")``；
- 打标权限回落业务对象的写权限点（默认 update，白名单可按资源声明 method），标签
  本身的 CRUD 走独立 4 个权限点；
- 过滤：``?tag=<id|name>``（多值 AND 语义），与数据权限编译器叠加；元数据筛选字段与
  列表过滤后端等消费侧装配在 :mod:`system.services.tag_filters`。
"""

from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import CharField, Exists, OuterRef
from django.db.models.functions import Cast
from django.utils.translation import gettext_lazy as _

from common.core.package.availability import is_package_enabled
from common.utils import get_logger

logger = get_logger(__name__)

#: 一次最多替换的标签数（防误传超大列表）
MAX_TAGS_PER_OBJECT = 20

#: 列表预取把打标关联挂在这个实例属性上（``Prefetch(..., to_attr=TAGS_PREFETCH_ATTR)``）。
#: 不用默认的 ``_prefetched_objects_cache``：``GenericRelation`` 的预取要为每个对象重建一次
#: 关联管理器（``_apply_rel_filters``，20 行实测约占该预取 Python 开销的一半），``to_attr``
#: 只做一次 ``setattr``。读侧统一走 :func:`tags_for_instance`，两条路径输出一致；
#: 未预取的对象仍可 ``obj.tagged_items.all()`` 直查（结果相同，只是多一次查询）。
TAGS_PREFETCH_ATTR = "_prefetched_tags"


def taggable_model(resource: str) -> Any:
    """资源键 → 模型类（非白名单返回 None，fail-closed）。"""
    from django.apps import apps

    from system.models.tag import TAGGABLE_MODELS

    key = str(resource or "").strip().lower()
    if key not in TAGGABLE_MODELS:
        return None
    try:
        return apps.get_model(key)
    except LookupError:  # pragma: no cover - 白名单与模型注册不一致时的兜底
        logger.warning("taggable model not found: %s", key)
        return None


def resource_key(model: Any) -> str:
    return f"{model._meta.app_label}.{model._meta.model_name}".lower()


def taggable_resources() -> list[Any]:
    """白名单资源清单（前端选择器数据源）。"""
    from system.models.tag import TAGGABLE_MODELS

    return [{"key": key, "label": str(meta["label"])} for key, meta in TAGGABLE_MODELS.items()]


def taggable_visit(model: Any) -> tuple[str, str]:
    """对象打标所需的业务权限模板（白名单外返回空串）：返回 (method, path 模板)。"""
    from system.models.tag import TAGGABLE_MODELS

    meta = TAGGABLE_MODELS.get(resource_key(model)) or {}
    return str(meta.get("method") or "PATCH").upper(), str(meta.get("visit") or "")


def _kernel_user_can_visit(user: Any, method: str, path: str) -> bool:
    """内核侧访问判定（AI 包被摘除时回落，口径同 ``ai.contracts.user_can_visit``）。"""
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return False
    if getattr(user, "is_superuser", False):
        return True
    from common.core.permission import get_menu_pk, get_user_permission, match_permission_white_url

    if match_permission_white_url(method, path):
        return True
    try:
        permission_data = get_user_permission(user, method.upper())
    except Exception:  # noqa: BLE001 权限查询失败按无权限处理（fail-closed）
        logger.warning("check tag visit permission failed. user:%s", getattr(user, "pk", ""), exc_info=True)
        return False
    return bool(permission_data and get_menu_pk(permission_data, path))


def ensure_tag_permission(user: Any, model: Any, pk: Any) -> None:
    """打标权限校验：回落业务对象的写权限点（fail-closed，模板见 TAGGABLE_MODELS）。"""
    method, visit = taggable_visit(model)
    if not visit:
        raise DjangoValidationError(_("The object type cannot be tagged"))
    target = visit.replace("<pk>", str(pk))
    if is_package_enabled("ai"):
        from ai.contracts import user_can_visit

        allowed = user_can_visit(user, method, target)
    else:
        allowed = _kernel_user_can_visit(user, method, target)
    if not allowed:
        raise DjangoValidationError(_("You do not have permission to tag this object"))


def _data_scope_queryset(model: Any, user: Any) -> Any:
    """默认可见域：全局数据权限过滤（与各域列表页的 BaseDataPermissionFilter 同源）。"""
    from common.core.filter import get_filter_queryset

    return get_filter_queryset(model._default_manager.all(), user)


def _approval_instance_queryset(model: Any, user: Any) -> Any:
    """审批实例可见域：我发起 ∪ 待我审批 ∪ 我参与过 ∪ 我被抄送（列表页缺省页签同源）。"""
    if not is_package_enabled("approval"):
        # 审批包被摘除：该资源不可用，可见域按空集 fail-closed
        return model._default_manager.none()
    from approval.contracts import visible_instances_for

    return visible_instances_for(user)


#: 资源键 → 可见域工厂（与该域列表页取值域同口径）。打标白名单新增资源时必须在此
#: 登记可见性口径，未登记的类型 fail-closed：对象一律按不可见处理（404），不放宽放行。
VISIBLE_QUERYSETS = {
    "identity.userinfo": _data_scope_queryset,
    "file.uploadfile": _data_scope_queryset,
    "approval.approvalinstance": _approval_instance_queryset,
}


def visible_object_pks(user: Any, model: Any, pks: Any) -> set[str]:
    """批量可见性：一次数据权限查询求出可见主键集合（逐对象 exists 会放大 N 倍）。"""
    factory = VISIBLE_QUERYSETS.get(resource_key(model))
    if factory is None:
        return set()
    # 主键类型各异的批量入参（如整型主键混入 UUID 串）：逐项 to_python，非法项按不可见跳过，
    # 不能因一个坏 pk 让整批都判不可见（否则合法对象也被误报失败）
    valid_pks = []
    for pk in pks or []:
        try:
            model._meta.pk.to_python(pk)
        except (ValueError, TypeError, DjangoValidationError):
            continue
        valid_pks.append(pk)
    if not valid_pks:
        return set()
    try:
        queryset = factory(model, user).filter(pk__in=valid_pks)
        return {str(item) for item in queryset.values_list("pk", flat=True)}
    except (ValueError, DjangoValidationError):
        return set()


def ensure_object_visible(user: Any, model: Any, pk: Any) -> None:
    """查看级对象校验：目标对象必须落在请求者的用户可见域内（fail-closed）。

    打标读口与写口权限不同口径：写（assign / batch-assign）回落业务对象的更新权限点，
    读只要求「能看到该对象」，与各域列表页同源（普通模型走全局数据权限过滤，审批实例
    走审批域可见域）。对象不可见与不存在同响应（404），不泄露对象存在性；
    主键格式非法同按不可见处理。
    """
    from rest_framework.exceptions import NotFound

    factory = VISIBLE_QUERYSETS.get(resource_key(model))
    if factory is None:
        raise NotFound()
    try:
        visible = factory(model, user).filter(pk=pk).exists()
    except (ValueError, DjangoValidationError):
        # 主键取值与目标模型主键字段不匹配（如 UUID 主键传入任意串）按不可见处理
        visible = False
    if not visible:
        raise NotFound()


def tag_brief(tag: Any) -> dict[str, Any]:
    return {"pk": str(tag.pk), "name": tag.name, "color": tag.color or ""}


def tags_for_instance(obj: Any) -> list[Any]:
    """单对象标签列表（优先走预取结果，列表页零 N+1）。

    预取结果优先读 ``TAGS_PREFETCH_ATTR``；同时兼容把打标关联预取进
    ``_prefetched_objects_cache`` 的写法（旧调用面），两者都缺失时直查一次。
    """
    fetched = getattr(obj, TAGS_PREFETCH_ATTR, None)
    if fetched is not None:
        return [tag_brief(item.tag) for item in fetched if item.tag_id]
    prefetched = getattr(obj, "_prefetched_objects_cache", None)
    if prefetched is not None and "tagged_items" in prefetched:
        return [tag_brief(item.tag) for item in prefetched["tagged_items"] if item.tag_id]
    return [tag_brief(item.tag) for item in obj.tagged_items.select_related("tag").all() if item.tag_id]


def object_tags(model: Any, pk: Any) -> list[Any]:
    """按主键取标签（详情/打标后回显）。"""
    from system.models.tag import TaggedItem

    if not pk:
        return []
    content_type = ContentType.objects.get_for_model(model)
    rows = (
        TaggedItem.objects.filter(content_type=content_type, object_id=str(pk))
        .select_related("tag")
        .order_by("tag__name")
    )
    return [tag_brief(row.tag) for row in rows if row.tag_id]


def _valid_tag_ids(tag_ids: Any) -> list[str]:
    """收敛入参标签主键：非法 UUID 不进入查询，原值仍留在调用方的目标集合里。

    ``Tag`` 主键是 UUID：把任意字符串交给 ``filter(pk__in=...)`` 会抛
    Django ValidationError（DRF 兜底成 500）。非法值与「标签已不存在」同语义——
    单对象写入按 fail-closed 拒绝，批量写入逐对象记入失败明细，不整批 500。
    """
    from system.models.tag import Tag

    valid: list[str] = []
    for item in tag_ids or []:
        text = str(item or "").strip()
        if not text:
            continue
        try:
            Tag._meta.pk.to_python(text)
        except (ValueError, TypeError, DjangoValidationError):
            continue
        valid.append(text)
    return valid


def set_object_tags(model: Any, pk: Any, tag_pks: Any, user: Any = None) -> list[Any]:
    """全量替换对象标签（返回最新标签列表）；标签不存在即拒绝（fail-closed）。"""
    from django.db import transaction

    from system.models.tag import Tag, TaggedItem

    if pk in (None, ""):
        raise DjangoValidationError(_("The target object is required"))
    # 同一标签重复提交按集合语义去重：bulk_create 撞 (content_type, object_id, tag)
    # 唯一约束会直接 500
    wanted = list(dict.fromkeys(str(item) for item in (tag_pks or []) if str(item or "").strip()))
    if len(wanted) > MAX_TAGS_PER_OBJECT:
        raise DjangoValidationError(_("Too many tags (max {})").format(MAX_TAGS_PER_OBJECT))
    # 非法主键（非 UUID）不进入 filter：交给 ORM 会抛 ValidationError（DRF 兜底成 500），
    # 与「标签已不存在」同语义由下方 missing 统一拒绝
    tags = list(Tag.objects.filter(pk__in=_valid_tag_ids(wanted))) if wanted else []
    missing = set(wanted) - {str(tag.pk) for tag in tags}
    if missing:
        raise DjangoValidationError(_("Some tags no longer exist; refresh and retry"))
    if user is not None:
        # 写口与读口同口径：目标对象必须存在且落在调用者数据权限内，防止跨范围脏关联
        ensure_object_visible(user, model, pk)
    content_type = ContentType.objects.get_for_model(model)
    with transaction.atomic():
        TaggedItem.objects.filter(content_type=content_type, object_id=str(pk)).delete()
        TaggedItem.objects.bulk_create(
            [
                TaggedItem(
                    tag=tag,
                    content_type=content_type,
                    object_id=str(pk),
                    creator=user if getattr(user, "pk", None) else None,
                )
                for tag in tags
            ]
        )
    return object_tags(model, pk)


def _validate_batch_targets(
    raw_pks: Any,
    wanted_map: Any,
    existing_tag_ids: Any,
    visible_pks: Any,
    guard: Any,
) -> tuple[list[Any], list[Any]]:
    """批量打标逐对象校验（必填/可见/权限/上限/标签存在），返回 (可落库主键, 失败明细)。"""
    from rest_framework.exceptions import NotFound

    valid_pks, failed = [], []
    for raw_pk in raw_pks:
        pk = str(raw_pk)
        try:
            if raw_pk in (None, ""):
                raise DjangoValidationError(_("The target object is required"))
            if visible_pks is not None and pk not in visible_pks:
                raise NotFound()
            if guard is not None:
                guard(raw_pk)
            wanted = wanted_map[pk]
            if len(wanted) > MAX_TAGS_PER_OBJECT:
                raise DjangoValidationError(_("Too many tags (max {})").format(MAX_TAGS_PER_OBJECT))
            if set(wanted) - existing_tag_ids:
                raise DjangoValidationError(_("Some tags no longer exist; refresh and retry"))
        except (DjangoValidationError, NotFound) as exc:
            failed.append({"pk": pk, "reason": "; ".join(getattr(exc, "messages", None) or [str(exc)])})
            continue
        valid_pks.append(pk)
    return valid_pks, failed


def set_object_tags_batch(
    model: Any, pks: Any, tag_pks: Any, mode: Any = "add", user: Any = None, guard: Any = None
) -> tuple[list[Any], list[Any]]:
    """多对象批量打标：``mode`` 与批量端点同语义（add 合并去重 / remove 剔除 / replace 全量）。

    校验口径与单对象 ``set_object_tags`` 一致（目标主键必填、单对象标签数上限、标签必须
    已存在），数据访问批量化：现有关联一次读、标签存在性一次读、写关联一个事务
    （先删后 ``bulk_create(ignore_conflicts=True)``，同对象同标签的唯一约束兜底并发重复）、
    最新标签一次读回。逐对象先执行 ``guard(pk)``（打标权限回落由调用方定义）再做校验，
    任一对象失败只记入 ``failed`` 不阻断其余对象。返回 ``(changed, failed)``，
    条目顺序与 ``pks`` 一致；``changed`` 条目为 ``{"pk", "tags"}``，``failed`` 为 ``{"pk", "reason"}``。
    """
    from django.db import transaction

    from system.models.tag import Tag, TaggedItem

    raw_pks = list(pks or [])
    if not raw_pks:
        return [], []
    incoming = [str(item) for item in (tag_pks or []) if str(item or "").strip()]

    # 现有关联按对象一次读回（replace 全量替换不依赖现值，免读）
    current_map: dict[str, Any] = {}
    if mode != "replace":
        content_type = ContentType.objects.get_for_model(model)
        rows = TaggedItem.objects.filter(content_type=content_type, object_id__in=[str(pk) for pk in raw_pks])
        for row in rows.order_by("object_id", "tag__name"):
            current_map.setdefault(row.object_id, []).append(str(row.tag_id))

    # 逐对象计算目标标签集（add 去重合并 / remove 剔除 / 其余按全量替换）
    wanted_map: dict[str, Any] = {}
    for pk in (str(pk) for pk in raw_pks):
        current = current_map.get(pk, [])
        if mode == "add":
            wanted_map[pk] = list(dict.fromkeys([*current, *incoming]))
        elif mode == "remove":
            wanted_map[pk] = [item for item in current if item not in set(incoming)]
        else:
            wanted_map[pk] = incoming

    wanted_tag_ids = {item for wanted in wanted_map.values() for item in wanted}
    # 非法主键不进 filter（会抛 ValidationError 整批 500）：留在 wanted 里由下方
    # 「标签已不存在」判定逐对象记入 failed
    valid_tag_ids = _valid_tag_ids(wanted_tag_ids)
    existing_tag_ids = (
        {str(item) for item in Tag.objects.filter(pk__in=valid_tag_ids).values_list("pk", flat=True)}
        if valid_tag_ids
        else set()
    )

    changed: list[Any] = []
    # 可见性一次查询求出（逐对象 exists 会被大 pk 列表放大成 N 次数据权限编译）
    visible_pks = (
        visible_object_pks(user, model, [pk for pk in raw_pks if pk not in (None, "")]) if user is not None else None
    )
    valid_pks, failed = _validate_batch_targets(raw_pks, wanted_map, existing_tag_ids, visible_pks, guard)

    if valid_pks:
        content_type = ContentType.objects.get_for_model(model)
        creator = user if getattr(user, "pk", None) else None
        with transaction.atomic():
            TaggedItem.objects.filter(content_type=content_type, object_id__in=valid_pks).delete()
            TaggedItem.objects.bulk_create(
                [
                    TaggedItem(tag_id=tag_id, content_type=content_type, object_id=pk, creator=creator)
                    for pk in valid_pks
                    for tag_id in dict.fromkeys(wanted_map[pk])  # replace 入参可重复，落库按集合去重
                ],
                ignore_conflicts=True,
                # 批量入口的目标对象数不受限，显式分批避免单条 INSERT 超出后端绑定参数上限
                batch_size=500,
            )
        # 最新标签一次读回（按 tag 名排序，与单对象打标回显同序）
        latest: dict[str, Any] = {}
        rows = (
            TaggedItem.objects.filter(content_type=content_type, object_id__in=valid_pks)
            .select_related("tag")
            .order_by("object_id", "tag__name")
        )
        for row in rows:
            latest.setdefault(row.object_id, []).append(tag_brief(row.tag))
        changed = [{"pk": pk, "tags": latest.get(pk, [])} for pk in valid_pks]
    return changed, failed


def _tag_for_token(token: Any) -> Any:
    """单个过滤词（标签主键或名称）→ Tag 行；未命中返回 None。"""
    from system.models.tag import Tag

    text = str(token or "").strip()
    if not text:
        return None
    tag = None
    if _looks_like_pk(text):
        try:
            tag = Tag.objects.filter(pk=text).first()
        except (ValueError, TypeError, DjangoValidationError):
            # 长标签名恰好长得像主键（≥32 字符且含 "-"）：非 UUID 回退按名称解析，
            # 不能让一个筛选词把列表请求打成 500
            tag = None
    return tag or Tag.objects.filter(name=text).first()


def _looks_like_pk(token: str) -> bool:
    return len(token) >= 32 and "-" in token


def filter_by_tags(queryset: Any, model: Any, tokens: list[Any]) -> Any:
    """按标签过滤（多词 AND 语义）：用相关子查询避免把全量 object_id 物化进 IN。

    泛关联的 object_id 是文本列，用 ``Cast(pk, CharField)`` 对齐类型；每个标签一个
    ``Exists``，多标签 AND 由 SQL 直接执行，内存不随命中对象数增长。
    """
    from system.models.tag import TaggedItem

    content_type = ContentType.objects.get_for_model(model)
    for token in tokens:
        tag = _tag_for_token(token)
        if tag is None:
            return queryset.none()
        tagged = TaggedItem.objects.filter(
            content_type=content_type,
            tag=tag,
            object_id=Cast(OuterRef("pk"), output_field=CharField()),
        )
        queryset = queryset.filter(Exists(tagged))
    return queryset
