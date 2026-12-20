#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : server
# filename : filter
# author : ly_13
# date : 6/2/2023
import ipaddress
import uuid
from types import SimpleNamespace
from typing import Any

from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import (
    Q,
    QuerySet,
)
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from django_filters.constants import EMPTY_VALUES
from rest_framework.exceptions import NotAuthenticated
from rest_framework.exceptions import ValidationError as RestValidationError
from rest_framework.filters import BaseFilterBackend

from common.base.decorators import count_sql_queries, timeit
from common.cache.storage import CommonResourceIDsCache
from common.contracts import DataPermission, DeptInfo, apply_grant_row_scope
from common.core.cache_version import bump_version_key, init_version
from common.core.data_scope import ScopeResult, combine, compile_grant, has_relative_time_rules
from common.core.data_scope.menu_scope import resolve_scope_for_user, select_compiled_grants
from common.core.data_scope.scope_cache import get_or_compile
from common.core.request_memo import request_memo
from common.settings_contract import kernel_required_setting
from common.utils import get_logger

logger = get_logger(__name__)

# 授权池缓存：版本号在数据权限 / 部门 / 授权关系变更时自增（system/signal_handler.py 与
# identity/signal_handler.py），
# 让既有缓存条目立即不可达；TTL 仅兜底。缓存后端异常时静默回落直查，不影响权限结果。
# 键名走 CACHE_KEY_TEMPLATE（宿主可配前缀）：多环境共用同一 Redis 库时按前缀隔离，
# 否则一个环境的版本自增 / 失效会顶掉另一个环境的授权池；模板未配置回落本模块默认名。
GRANTS_CACHE_VERSION_KEY = "data_permission_grants_version"
GRANTS_CACHE_KEY = "data_permission_grants"
GRANTS_CACHE_TTL = 300


def _grants_cache_prefix(name: str, default: str) -> str:
    """授权池缓存键前缀（模板未登记该键时回落模块默认名，键名不会失控）。"""
    template = kernel_required_setting("CACHE_KEY_TEMPLATE")
    return str(template.get(name, default) or default)


def _grants_version_key() -> str:
    """授权池版本号键（含宿主前缀）。"""
    return _grants_cache_prefix("data_permission_grants_version_key", GRANTS_CACHE_VERSION_KEY)


def _grants_cache_key(version: Any, object_pk: Any, dept_pk: Any, menu_pk: Any, scope_key: str) -> str:
    """授权池条目键（含宿主前缀）：与版本号键同命名空间，隔离口径一致。"""
    prefix = _grants_cache_prefix("data_permission_grants_key", GRANTS_CACHE_KEY)
    return f"{prefix}_{version}_{object_pk}_{dept_pk}_{menu_pk}_{scope_key}"


def invalidate_data_permission_grants_cache() -> None:
    """失效授权池缓存（数据权限 / 部门 / 用户或部门-授权关系变更时调用）：翻转版本号。

    历史实现的初值是 128 位随机数，``INCR`` 必然越界报错，每次失效靠捕获异常后整体改写
    一个新随机值（4 轮往返）；现与权限版本共用同一翻转原语（自增 2 轮；不可自增的历史值
    自动改写收敛）。
    """
    bump_version_key(_grants_version_key())


def _grants_cache_version() -> Any:
    """当前授权池缓存版本号；缓存不可用时返回 None（调用方跳过缓存直查）。"""
    version_key = _grants_version_key()
    try:
        version = cache.get(version_key)
    except Exception:  # noqa: BLE001 数据权限缓存故障降级并告警，不阻断查询
        logger.warning("read data permission grants cache version failed", exc_info=True)
        return None
    if version is None:
        # 初值不可复现：版本键被驱逐后若回落固定值，撤销前写入的同版本条目会重新可达
        return init_version(version_key)
    try:
        return int(version)
    except (TypeError, ValueError):
        logger.warning("data permission grants cache version is corrupt, skip cache. value:%r", version)
        return None


#: 调用方未显式传入版本号时的占位（``None`` 表示「缓存不可用、跳过缓存」，不能兼作缺省）
_VERSION_UNSET = object()


def _load_grants(user_obj: Any, dq: Any, scope_key: str = "", version: Any = _VERSION_UNSET) -> Any:
    """加载授权池（部门祖先链授权 + 个人授权）。

    单次 OR 查询取代旧实现的「部门 / 个人」两次查询；结果按
    (版本, 用户, 部门, 菜单上下文) 短缓存，命中时零 SQL。同一授权行同时命中部门与个人时由
    distinct 去重——同池 OR 合并对重复授权不敏感，编译结果与旧实现等价。

    ``version``：授权池版本号；调用方已读过时传入以省一次往返，缺省时自行读取。
    """
    dept = user_obj.dept
    dept_pk = dept.pk if dept and dept.pk else ""
    menu_pk = getattr(user_obj, "menu", None) or ""
    if version is _VERSION_UNSET:
        version = _grants_cache_version()
    cache_key = _grants_cache_key(version, user_obj.pk, dept_pk, menu_pk, scope_key)
    if version is not None:
        try:
            cached = cache.get(cache_key)
        except Exception:  # noqa: BLE001 数据权限缓存故障降级并告警，不阻断查询
            cached = None
            logger.warning("read data permission grants cache failed", exc_info=True)
        if cached is not None and all(isinstance(item, dict) and "menu_ids" in item for item in cached):
            # rules / mode_type / menu_ids 是编译与范围选择所需全部字段：
            # 构造轻量对象，避免逐行取 ORM 实例
            return [
                SimpleNamespace(
                    rules=item["rules"],
                    mode_type=item["mode_type"],
                    menu_ids=frozenset(item["menu_ids"]),
                )
                for item in cached
            ]

    conditions = Q(userinfo=user_obj)
    # 角色维度的数据权限：用户启用的角色（未软删，且在启用部门上挂载的角色同样生效）
    role_source = Q(userrole__userinfo=user_obj)
    if dept_pk:
        # 递归取祖先链（含自身，树缓存 60s），仅启用部门上的授权生效
        chain = [str(pk) for pk in DeptInfo.recursion_dept_info(dept_pk, is_parent=True)]
        active_chain = [
            str(pk) for pk in DeptInfo.objects.filter(pk__in=chain, is_active=True).values_list("pk", flat=True)
        ]
        if active_chain:
            conditions |= Q(deptinfo__in=active_chain)
        role_source |= Q(userrole__deptinfo=dept, userrole__deptinfo__is_active=True)
    conditions |= Q(userrole__is_active=True, userrole__deleted_at__isnull=True) & role_source
    grant_rows = list(
        DataPermission.objects.filter(is_active=True).filter(conditions).filter(dq).distinct().prefetch_related("menu")
    )
    grants = [
        SimpleNamespace(
            rules=g.rules,
            mode_type=g.mode_type,
            menu_ids=frozenset(str(menu.pk) for menu in g.menu.all()),
        )
        for g in grant_rows
    ]
    if version is not None:
        try:
            cache.set(
                cache_key,
                [{"rules": g.rules, "mode_type": g.mode_type, "menu_ids": sorted(g.menu_ids)} for g in grants],
                GRANTS_CACHE_TTL,
            )
        except Exception:  # noqa: BLE001 数据权限缓存故障降级并告警，不阻断查询
            logger.warning("cache data permission grants failed", exc_info=True)
    return grants


@timeit
@count_sql_queries
def get_filter_queryset(queryset: QuerySet, user_obj: Any, extra_grants: Any = None, fallback_q: Any = None) -> Any:
    """数据权限过滤入口（薄壳；规则编译与代数在 common/core/data_scope/ 包）。

    合并语义（对齐行业「取最宽生效」）：
    - 部门祖先链（含本部门，仅启用部门）与个人授权汇入同一授权池；
    - 池内各授权组的结果统一「或」合并，组内多规则仍按授权自身 mode_type；
    - 菜单上下文：授权 menu 为空 = 通用；否则按「显式 action 覆盖 + 同资源 list
      缺省回退」选择（menu 属性由 IsAuthenticated 在权限校验时写入 request.user）——
      当前 action 有可用显式授权时只用它，list 不参与；没有时才回退同资源 list；
    - 无任何适用授权 → none()（fail-closed 保留）；
    - 「全部数据」规则 = ALLOW_ALL 哨兵，在任何层级正确生效。

    extra_grants：额外参与本次编译的授权（如试算草稿的未落库 DataPermission 实例）。
    调用方需自行保证其菜单上下文已判定；该参数不改变正常请求路径的行为。

    fallback_q：仅当「对该模型没有任何适用授权」时生效的安全兜底范围（Q 对象）。
    缺省 None = 保持 fail-closed；显式授权的优先级不受影响（有适用授权即按授权求值）。

    解析结果两级复用（授权池版本号 ``_grants_cache_version`` 进缓存键，变更即不可达）：
    请求内 memo——同一请求多次调用（过滤后端 + 写侧范围校验）只解析一次；
    进程级编译缓存——「解析 → 拼 Q → SQL 预编译探测」不再每请求重做。
    含相对时间规则（``value.date``）、带试算草稿或缓存不可用时不进进程级缓存。
    """
    if not kernel_required_setting("PERMISSION_DATA_ENABLED") or queryset is None:
        return queryset

    if user_obj.is_superuser:
        logger.debug(f"superuser: {user_obj.username}. return all queryset {queryset.model._meta.label_lower}")
        return queryset

    # 候选范围 = 当前 action + 同资源 list；具体用哪一组由 select_compiled_grants
    # 按「显式配置优先、未配置回退 list」决定（显式授权以对当前模型可编译为准）。
    version = _grants_cache_version()
    scope = resolve_scope_for_user(user_obj)
    candidate_menus = scope.candidate_pks if scope else frozenset()
    if candidate_menus:
        dq = Q(menu__isnull=True) | Q(menu__isnull=False, menu__pk__in=candidate_menus)
        scope_key = "|".join(sorted(candidate_menus))
    else:
        dq = Q(menu__isnull=True)
        scope_key = ""

    model = queryset.model
    dept_pk = getattr(user_obj, "dept_id", None) or ""
    memoizable = version is not None and not extra_grants

    def _resolve() -> Any:
        """授权池加载 + 编译组合，返回 ``(是否有授权, 组合后的范围或 None)``。"""
        # 部门授权与个人授权同池「或」合并（单次查询 + 版本化缓存，见 _load_grants）
        grants = _load_grants(user_obj, dq, scope_key, version)
        for grant in extra_grants or []:
            # 试算草稿等临时授权：不落库，直接参与本次编译；menu_ids 由调用方按草稿绑定设置
            if not hasattr(grant, "menu_ids"):
                grant.menu_ids = frozenset()
            grants.append(grant)
        if not grants:
            return (False, None)

        def _combine() -> Any:
            """选中并组合适用授权；没有适用授权返回 None（调用方按「无授权」兜底）。"""
            compiled = [(dp, compile_grant(dp, model, user_obj)) for dp in grants]
            selected = select_compiled_grants(compiled, scope)
            if not selected:
                return None
            return combine([result for _, result in selected])

        if memoizable and not has_relative_time_rules(grants):
            compile_key = ("data_scope_compile", version, user_obj.pk, dept_pk, scope, model._meta.label_lower)
            combined = get_or_compile(compile_key, _combine)
        else:
            combined = _combine()
        return (combined is not None, combined)

    if memoizable:
        memo_key = ("data_scope_resolve", version, user_obj.pk, dept_pk, scope, model._meta.label_lower)
        has_grants, combined = request_memo(memo_key, _resolve)
    else:
        has_grants, combined = _resolve()

    if not has_grants:
        if fallback_q is not None:
            logger.debug(f"get filter end. {model._meta.label} : no grant, use fallback scope")
            return queryset.filter(fallback_q)
        logger.debug(f"get filter end. {model._meta.label} : no grant, return none")
        return queryset.none()

    if combined.kind == ScopeResult.KIND_ALLOW:
        logger.debug(f"{model._meta.label_lower} : all queryset")
        return queryset
    if combined.kind == ScopeResult.KIND_DENY:
        logger.debug(f"get filter end. {model._meta.label} : deny all")
        return queryset.none()
    logger.debug(f"get filter end. {model._meta.label} : {combined.q}")
    return queryset.filter(combined.q)


def assert_within_data_scope(queryset: Any, user_obj: Any, message: Any, pks: Any = None) -> None:
    """写侧载荷范围校验：目标对象/归属值必须在数据权限可见范围内。

    与读侧同源（``get_filter_queryset``）：可见即可写、不可见即拒（fail-closed）——
    对象级写侧已由 ``get_object()`` → ``filter_queryset`` 统一拦截（按 pk 定位越界 404），
    本函数补「载荷级」面：创建时的归属字段、改归属、关系字段赋值。

    空目标（无值/空数组）由调用方先行短路；超管与 ``PERMISSION_DATA_ENABLED``
    关闭时由 ``get_filter_queryset`` 自身直通，行为与既有读侧一致。
    """
    if user_obj is None:
        raise RestValidationError(message)
    allowed = get_filter_queryset(queryset, user_obj)
    if allowed is None:
        raise RestValidationError(message)
    if pks is None:
        if not allowed.exists():
            raise RestValidationError(message)
        return
    # 多值调用：每一个目标 pk 都必须可见，而不是「交集非空」
    targets = {str(pk) for pk in pks if pk not in (None, "")}
    visible = {str(pk) for pk in allowed.filter(pk__in=targets).values_list("pk", flat=True)}
    if targets - visible:
        raise RestValidationError(message)


class _CurrentUserFieldFilter(BaseFilterBackend):
    """按「当前登录用户」过滤指定字段（子类声明 ``filter_field``）。"""

    filter_field = ""

    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> Any:
        if request.user and request.user.is_authenticated:
            return queryset.filter(**{self.filter_field: request.user})
        raise NotAuthenticated(_("Unauthorized authentication"))


class OwnerUserFilter(_CurrentUserFieldFilter):
    """按所有者过滤（``owner`` = 当前用户）。"""

    filter_field = "owner"


class CreatorUserFilter(_CurrentUserFieldFilter):
    """按创建者过滤（``creator`` = 当前用户）。"""

    filter_field = "creator"


class BaseDataPermissionFilter(BaseFilterBackend):
    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> Any:
        # 视图可声明「无适用授权时的安全兜底范围」（仅显式授权的视图启用；
        # 未声明 = fail-closed，保持其它模型的现有语义）
        fallback_provider = getattr(view, "data_permission_fallback_q", None)
        fallback_q = fallback_provider(request) if callable(fallback_provider) else None
        queryset = get_filter_queryset(queryset, request.user, fallback_q=fallback_q)
        # 应用行级授权：AND 叠加在数据权限之后（超管 owner 同样生效）
        return apply_grant_row_scope(request, queryset)


class UUIDPkFilter(filters.CharFilter):
    """UUID 主键型查询参数：非法值返回 400（不是 500）。

    ``CharFilter`` 把原始串直接交给 ORM，``UUIDField.to_python`` 会在查询集求值时
    抛 ValidationError → 500。查询参数错误属于客户端问题，在过滤阶段就拒绝。
    """

    def filter(self, queryset: Any, value: Any) -> Any:
        if value in EMPTY_VALUES:
            return queryset
        try:
            uuid.UUID(str(value))
        except (AttributeError, TypeError, ValueError):
            raise RestValidationError({self.field_name: _("Invalid primary key")}) from None
        return super().filter(queryset, value)


class TypedPkFilter(filters.CharFilter):
    """主键型查询参数：按模型主键字段类型归一，非法值 400（不是 500）。

    各模型主键类型不一（UUID 与自增整数混用）：固定为 ``NumberFilter`` 时，
    UUID 主键模型收到 ``?pk=<uuid>`` 会被数值校验拦成 400，收到 ``?pk=1``
    才进 ORM 并在查询集求值时抛 Django ValidationError → 500。
    """

    def filter(self, queryset: Any, value: Any) -> Any:
        if value in EMPTY_VALUES:
            return queryset
        model = queryset.model
        field = model._meta.pk if self.field_name == "pk" else model._meta.get_field(self.field_name)
        if getattr(field, "is_relation", False):
            field = field.target_field
        try:
            cleaned = field.to_python(value)
        except (DjangoValidationError, ValueError, TypeError):
            raise RestValidationError({self.field_name: _("Invalid primary key")}) from None
        return queryset.filter(**{self.field_name: cleaned})


class IPAddressSearchFilter(filters.CharFilter):
    """IP 关键字过滤：完整 IP 走等值（可命中 B-tree），部分串回落 icontains。

    ``GenericIPAddressField`` 在 PostgreSQL 是 inet 类型，``icontains`` 会编译成
    ``UPPER(HOST(column)) LIKE ...``，函数表达式用不上列上的 B-tree 索引；而日志页
    的 IP 过滤通常是完整地址（排障时按来源 IP 精确定位）。此处把合法 IP 改写为
    ``exact``（inet 等值，命中 ``idx_oplog_ip`` 一类索引），非法值/部分串保留原有
    ``icontains`` 语义（含 IPv6 片段）。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("lookup_expr", "icontains")
        super().__init__(*args, **kwargs)

    def filter(self, queryset: Any, value: Any) -> Any:
        if value in EMPTY_VALUES:
            return queryset
        keyword = str(value).strip()
        try:
            address = ipaddress.ip_address(keyword)
        except ValueError:
            return super().filter(queryset, keyword)
        return queryset.filter(**{f"{self.field_name}__exact": str(address)})


class BaseFilterSet(filters.FilterSet):
    pk = TypedPkFilter(field_name="pk")
    spm = filters.CharFilter(field_name="spm", method="get_spm_filter")
    creator = filters.NumberFilter(field_name="creator")
    modifier = filters.NumberFilter(field_name="modifier")
    dept_belong = filters.UUIDFilter(field_name="dept_belong")
    created_time = filters.DateTimeFromToRangeFilter(field_name="created_time")
    updated_time = filters.DateTimeFromToRangeFilter(field_name="updated_time")
    description = filters.CharFilter(field_name="description", lookup_expr="icontains")

    def get_spm_filter(self, queryset: Any, name: str, value: Any) -> Any:
        pks = CommonResourceIDsCache(value).get_storage_cache()
        if pks:
            return queryset.filter(pk__in=pks)
        # spm 缺失/过期必须 fail-closed：selected 范围绝不能静默放行为全量
        # （异步导出重放在队列积压超过 spm TTL 时，曾因此把勾选导出退化成全量导出）
        raise RestValidationError(_("Resource selection has expired, please reselect"))


# 实现拆至 common.core.controlled_lookup：经模块级 __getattr__ 延迟再导出（保持调用面，避免循环导入）。
_MOVED_EXPORTS = ("ControlledLookupFilterBackend", "PkMultipleChoiceField", "PkMultipleFilter")


def __getattr__(name: str) -> Any:
    if name in _MOVED_EXPORTS:
        from importlib import import_module

        return getattr(import_module("common.core.controlled_lookup"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
