#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""BaseViewSet：所有 ViewSet 的公共基类。

查询集优化（select_related / prefetch_related 自动推断）、action 级 serializer
选择、文件导出绕过分页。拆分自 modelset.py，行为保持不变。
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Prefetch, QuerySet
from rest_framework import serializers
from rest_framework.exceptions import NotFound

from common.contracts import ensure_impact_confirmed
from common.core.fields_related import M2M_PREFETCH_ATTR_PREFIX
from common.core.modelset.field_scope import trim_request_query_params
from common.core.serializers import BaseModelSerializer, field_permission_enabled
from common.utils import get_logger

if TYPE_CHECKING:  # 宿主 ViewSet 提供的接口（mixin 模式）
    from rest_framework.request import Request

logger = get_logger(__name__)


def _explicit_prefetch_roots(prefetch_fields: Sequence[Any]) -> set[str]:
    """显式预取的「首段关系名」集合（``menu__meta`` → ``menu``；``Prefetch`` 取 lookup 首段）。

    自动推断的 ``to_attr`` 改写按首段判重：显式声明 ``menu__meta`` 时，若再自动加一条
    ``Prefetch("menu", to_attr=...)``，两者的关联对象是**两批不同实例**——嵌套预取把
    ``meta`` 缓存填在默认预取的那批上，而序列化读的是 ``to_attr`` 那批，于是每行仍各查
    一次 meta（实测 10 行 × 2 菜单 = 21 条 menumeta 查询），同时多一条重复的关联查询。
    """
    roots = set()
    for item in prefetch_fields:
        lookup = getattr(item, "prefetch_through", None) or str(item)
        roots.add(str(lookup).split("__", 1)[0])
    return roots


def _m2m_to_attr_prefetch(name: str, model: Any) -> Any:
    """自动推断的多对多预取改写成 ``to_attr`` 预取（读取侧见 ``BaseManyRelatedField``）。

    Django 的默认预取要为每个对象 ``getattr(obj, 管理器)`` + ``manager.get_queryset()``
    并把结果绑回 ``_prefetched_objects_cache``——20 行 × 3 个多对多实测约 1.6ms/请求，
    而 ``to_attr`` 只做一次 ``setattr``。预取查询本身不变（同一张关联表、同一排序），
    关联模型默认管理器的 queryset 与关联管理器同源（Django 的关联管理器以上述类为基类）。

    无法改写时原样返回字段名（非多对多 / 字段解析失败），行为与改写前一致。
    """
    if model is None:
        return name
    try:
        model_field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return name
    if not model_field.many_to_many:
        return name
    related = model_field.related_model._default_manager.all()
    return Prefetch(name, queryset=related, to_attr=M2M_PREFETCH_ATTR_PREFIX + name)


#: 预取自动推断的类级缓存：键 = (序列化器类, 字段面指纹) → (select_related, prefetch_related)。
#: 推断要完整实例化一次序列化器（构建全部字段并绑定字典字段，列表接口实测约 2ms/次），
#: 而结果只取决于「序列化器类 + 决定字段面的请求维输入」：后者折进指纹即可跨请求复用，
#: 列表热路径（含按角色字段白名单收窄的普通用户请求）每请求省下一次完整实例化。
#: 指纹覆盖 ``BaseModelSerializer.get_allow_fields`` 的全部收窄来源（见
#: ``BaseViewSet._field_panel_fingerprint``），同指纹必同字段面，不会串字段权限。
_RELATED_FIELDS_CACHE: dict[tuple[Any, tuple[Any, ...]], tuple[list[str], list[str]]] = {}
#: 缓存条目上限：指纹维度有限（角色白名单 × ``?fields=`` × 应用授权），超出即整表清理，
#: 防二开把 ``?fields=`` 当成自由维度把进程内存刷爆
_RELATED_FIELDS_CACHE_LIMIT = 256


def _panel_names(source: Any, model_label: Any, *, empty_means_all: bool) -> tuple[str, ...] | None:
    """字段面白名单条目的指纹段（调用方据此判断「是否参与收窄」）。

    ``empty_means_all=True``（角色/菜单字段白名单 ``request.fields``）：只有「已装载且
    非空」的字典才参与收窄，缺失或空字典视为不收窄（与 ``get_allow_fields`` 的判定一致）。
    ``empty_means_all=False``（应用字段授权 ``api_grant_fields``）：区分「该模型无规则
    = 不收窄」与「规则为空 = 全拒」——前者返回 None，后者返回空元组。
    """
    if not isinstance(source, dict) or model_label is None:
        return None
    if model_label not in source:
        return () if empty_means_all and source else None
    return tuple(sorted(str(item) for item in (source.get(model_label) or ())))


def _store_related_fields_cache(cache_key: tuple[Any, tuple[Any, ...]], result: Any) -> None:
    """写入类级预取推断缓存；条目超上限时整表清理（指纹维度有限，简单策略够用）。"""
    if len(_RELATED_FIELDS_CACHE) >= _RELATED_FIELDS_CACHE_LIMIT:
        _RELATED_FIELDS_CACHE.clear()
    _RELATED_FIELDS_CACHE[cache_key] = result


class BaseViewSet:
    #: 当前请求命中的 action 名（DRF ViewSetMixin 在 initialize_request 中按方法写入）
    action: str
    #: 声明式权限码：action 名 -> 权限码（``动作:资源``）或按优先级排列的权限码元组；
    #: 缺省空字典 = 未声明，运行时继续按 URL 匹配权限点（双轨并存，按视图切换）
    permission_map: dict[str, str | tuple[str, ...]] = {}
    extra_filter_class: Sequence[type] = []
    #: 关闭字段权限对筛选 / 排序参数的收敛：视图自担字段可见性（如筛选面与序列化输出
    #: 不同源的专用查询视图）时显式声明 True；缺省与序列化器字段裁剪同口径收敛
    ignore_field_scope = False

    if TYPE_CHECKING:  # 宿主 ViewSet 提供的接口（mixin 模式）
        request: "Request"
        values_queryset: Any
        filter_backends: Sequence[type]
    # 查询优化：显式声明的关联字段，在所有 action 生效，支持 creator__dept 嵌套写法
    select_related_fields: tuple[str, ...] = ()
    prefetch_related_fields: tuple[str, ...] = ()
    # 是否根据 serializer 的关联字段自动推断 select_related / prefetch_related
    auto_prefetch_related = True
    # 自动推断仅在这些 action 生效（这些 action 会逐行序列化关联对象，存在 N+1 查询）
    auto_prefetch_actions = ("list", "retrieve", "export_data")

    def perform_destroy(self, instance: Any) -> Any:
        # 引用保护：登记在 IMPACT_GUARD_MODELS 的模型有影响面时要求显式确认
        # （未登记模型零开销直接放行）
        ensure_impact_confirmed(self, self.request, instances=[instance])
        return instance.delete()

    def get_object(self) -> Any:
        """详情路由统一入口：非法主键归一为 404，而不是 500。

        DRF 的 ``get_object`` 把 URL 主键原样交给 ``filter()``：UUID 主键模型收到
        非法串抛 Django ValidationError、自增主键模型收到非数字抛 ValueError，
        都发生在查询集求值前，内置处理器识别不了而被兜成 500。主键形态错误与
        「对象不存在」是同一类结果（这条 URL 没有对应资源），统一按 404 返回。
        """
        self._assert_lookup_value_valid()
        return super().get_object()  # type: ignore[misc]  # 宿主 ViewSet 提供基类实现（mixin 模式）

    def _assert_lookup_value_valid(self) -> None:
        """按模型字段类型预校验 URL 里的主键（与 ``TypedPkFilter`` 同口径）。

        只校验形态、不参与查询：形态非法即 404，正常值仍交给 DRF 的
        ``filter_queryset`` + ``get_object_or_404``，不改变既有「不存在」语义。
        """
        lookup_field = getattr(self, "lookup_field", "pk")
        lookup = getattr(self, "lookup_url_kwarg", None) or lookup_field
        raw = (getattr(self, "kwargs", None) or {}).get(lookup)
        model = getattr(getattr(self, "queryset", None), "model", None)
        if raw is None or model is None:
            return
        try:
            field = model._meta.get_field(lookup_field)
        except FieldDoesNotExist:
            return
        if getattr(field, "is_relation", False):
            field = field.target_field
        try:
            field.to_python(raw)
        except (DjangoValidationError, ValueError, TypeError) as exc:
            raise NotFound() from exc

    def filter_queryset(self, queryset: Any) -> Any:
        # 字段权限先于任何后端：不可见字段的筛选 / 排序参数从查询串移除（各后端读到的
        # 即收敛后的 query_params；不满足条件时零开销，见 field_scope.trim_request_query_params）
        trim_request_query_params(self, getattr(self, "request", None), queryset)
        # 有序去重（dict.fromkeys）：`set()` 的迭代顺序不定，多后端组合时过滤顺序
        # 会随哈希漂移——数据权限/受控 lookup 等后端的求值顺序必须稳定可预期
        backends = dict.fromkeys(list(self.filter_backends) + list(self.extra_filter_class or []))
        for backend in backends:
            queryset = backend().filter_queryset(self.request, queryset, self)
        return self.optimize_queryset(queryset)

    def get_queryset(self) -> Any:
        if getattr(self, "values_queryset", None):
            return self.values_queryset
        return super().get_queryset()  # type: ignore[misc]  # 宿主 ViewSet 提供基类实现（mixin 模式）

    def optimize_queryset(self, queryset: Any) -> Any:
        """
        为 queryset 应用 select_related / prefetch_related，消除列表/导出序列化时的 N+1 查询：
        - 显式声明的字段在所有 action 生效；
        - 自动推断的字段仅在 auto_prefetch_actions 中的 action 生效，其中多对多改写为
          ``to_attr`` 预取（省掉逐对象重建关联管理器，读取侧由 ``BaseManyRelatedField`` 对齐）；
        - 非 QuerySet（如自定义视图返回的列表）直接透传。
        """
        auto_enabled = self.auto_prefetch_related and getattr(self, "action", None) in self.auto_prefetch_actions
        if not isinstance(queryset, QuerySet) or not (
            auto_enabled or self.select_related_fields or self.prefetch_related_fields
        ):
            return queryset
        select_fields = list(self.select_related_fields or ())
        explicit_prefetch = list(self.prefetch_related_fields or ())
        prefetch_fields: list[Any] = list(explicit_prefetch)
        if auto_enabled:
            auto_select, auto_prefetch = self.get_serializer_related_fields()
            select_fields += [field for field in auto_select if field not in select_fields]
            model = getattr(queryset, "model", None)
            explicit_roots = _explicit_prefetch_roots(explicit_prefetch)
            for name in auto_prefetch:
                # 视图显式声明优先（含 `a__b` 嵌套路径）：保留默认预取语义
                # （关联管理器可直接复用，嵌套预取的缓存也只填在默认预取的实例上）
                if name in explicit_roots:
                    continue
                prefetch_fields.append(_m2m_to_attr_prefetch(name, model))
        if select_fields:
            queryset = queryset.select_related(*select_fields)
        if prefetch_fields:
            queryset = queryset.prefetch_related(*prefetch_fields)
        return queryset

    def get_serializer_related_fields(self) -> Any:
        """
        从当前 action 对应 serializer 的字段推断需要预取的关联字段：
        - ManyRelatedField（M2M/反向关联）序列化时每行都会执行 value.all()，需要 prefetch_related；
        - FK/OneToOne 的非 pk-only 关联字段（如 BasePrimaryKeyRelatedField）每行都会访问关联对象，
          需要 select_related；仅输出 pk 的字段走 DRF 的 attname 优化，不产生额外查询。
        推断结果按视图实例缓存（视图实例与请求同生命周期），并按「序列化器类 + 字段面指纹」
        复用 ``_RELATED_FIELDS_CACHE`` 的类级结果——列表热路径每请求省一次完整实例化。
        """
        cached = getattr(self, "_serializer_related_fields", None)
        if cached is not None:
            return cached
        serializer_class = self.get_serializer_class()
        fingerprint = self._field_panel_fingerprint(serializer_class)
        if fingerprint is not None:
            shared = _RELATED_FIELDS_CACHE.get((serializer_class, fingerprint))
            if shared is not None:
                self._serializer_related_fields = shared
                return shared
        select_related, prefetch_related, complete = self._infer_serializer_related_fields()
        result = (select_related, prefetch_related)
        # 推断不完整（异常只保留已收集部分）不写类级缓存：避免把偶发失败固化到进程生命周期
        if complete and fingerprint is not None:
            _store_related_fields_cache((serializer_class, fingerprint), result)
        self._serializer_related_fields = result
        return result

    def _field_panel_fingerprint(self, serializer_class: Any) -> tuple[Any, ...] | None:
        """序列化器字段面的请求维指纹；None = 无法安全复用（逐请求推断）。

        覆盖 ``BaseModelSerializer.get_allow_fields`` 的全部收窄来源：``?fields=`` 子集、
        角色/菜单字段白名单（``request.fields``）、应用字段级授权
        （``request.api_grant_fields``）、字段权限总开关、超管与请求级豁免。
        同指纹 ⇒ 同字段面，因此缓存结果与逐请求推断等价，不会让某个请求的预取面
        串到另一个权限集合上（推断只决定「预取哪些关联」，序列化输出仍由各请求
        自己的字段权限裁决）。

        指纹只做粗粒度区分（宁可多分几档导致少命中，也不合并不同字段面）；无请求上下文
        时序列化器 fail-closed 裁空字段，同样不入缓存。
        """
        request = getattr(self, "request", None)
        if request is None:
            return None
        params = getattr(request, "query_params", None)
        if params is None:
            params = getattr(request, "GET", None) or {}
        fields_param = params.get("fields") if hasattr(params, "get") else None
        model = getattr(getattr(serializer_class, "Meta", None), "model", None)
        model_label = model._meta.label_lower if model is not None else None
        return (
            fields_param or None,
            _panel_names(getattr(request, "fields", None), model_label, empty_means_all=True),
            _panel_names(getattr(request, "api_grant_fields", None), model_label, empty_means_all=False),
            bool(getattr(request, "ignore_field_permission", False)),
            bool(getattr(getattr(request, "user", None), "is_superuser", False)),
            field_permission_enabled(),
        )

    def _infer_serializer_related_fields(self, serializer_class: Any = None) -> Any:
        """实例化序列化器推断关联字段，返回 ``(select, prefetch, 是否完整推断)``。"""
        select_related: list[str] = []
        prefetch_related: list[str] = []
        try:
            serializer_class = serializer_class or self.get_serializer_class()
            model = getattr(getattr(serializer_class, "Meta", None), "model", None)
            if model is None:
                raise ValueError(f"{serializer_class.__name__} has no Meta.model")
            # 与 BaseViewSet.get_serializer 同口径应用 ``?fields=`` 子集；字段权限白名单由
            # BaseModelSerializer 读 thread-local 请求自行收窄，避免这里依赖视图初始化状态。
            serializer_kwargs: dict[str, Any] = {}
            request = getattr(self, "request", None)
            params = getattr(request, "query_params", None)
            if params is None and request is not None:
                params = getattr(request, "GET", None)
            fields_param = params.get("fields") if params is not None and hasattr(params, "get") else None
            if fields_param and issubclass(serializer_class, BaseModelSerializer):
                serializer_kwargs["fields"] = [item.strip() for item in fields_param.split(",") if item.strip()][:100]
            serializer = serializer_class(**serializer_kwargs)
            for field_name, field in serializer.fields.items():
                source = field.source or field_name
                if source == "*":
                    continue
                if not getattr(field, "child_relation", None):
                    if not isinstance(field, serializers.RelatedField) or field.use_pk_only_optimization():
                        continue
                try:
                    model_field = model._meta.get_field(source)
                except FieldDoesNotExist:
                    continue
                if not model_field.is_relation:
                    continue
                related = select_related if model_field.many_to_one or model_field.one_to_one else prefetch_related
                if source not in related:
                    related.append(source)
        except Exception as e:  # noqa: BLE001 prefetch 自动推断失败仅告警
            logger.warning(f"auto infer prefetch related fields failed on {self.__class__.__name__}: {e}")
            return select_related, prefetch_related, False
        return select_related, prefetch_related, True

    def paginate_queryset(self, queryset: Any) -> Any:
        # 文件导出忽略分页：按 action 判定——export-data 缺省格式也是 xlsx，
        # 只认 type 参数时「不传 type 的缺省导出」会被分页截断成第一页（静默丢数据）
        if self.action == "export_data" or (
            self.request.query_params.get("type") in ["csv", "xlsx"] and self.request.path_info.endswith("export-data")
        ):
            return None
        return super().paginate_queryset(queryset)  # type: ignore[misc]  # 宿主 ViewSet 提供基类实现（mixin 模式）

    def get_serializer(self, *args: Any, **kwargs: Any) -> Any:
        """``?fields=`` 字段子集：只收窄可见字段（与字段权限 / 应用授权求交），
        不扩大任何字段面；仅 GET 生效（写路径语义不变），非 BaseModelSerializer 视图自动忽略。
        """
        if getattr(self.request, "method", None) == "GET" and "fields" not in kwargs:
            fields_param = self.request.query_params.get("fields")
            if fields_param:
                serializer_class = self.get_serializer_class()
                if issubclass(serializer_class, BaseModelSerializer):
                    # 上限 100：防超长参数；实际生效范围仍由序列化器声明与字段权限决定
                    kwargs["fields"] = [item.strip() for item in fields_param.split(",") if item.strip()][:100]
        return super().get_serializer(*args, **kwargs)  # type: ignore[misc]  # 宿主 ViewSet 提供基类实现（mixin 模式）

    def get_serializer_class(self) -> Any:
        action_serializer_name = f"{self.action}_serializer_class"
        action_serializer_class = getattr(self, action_serializer_name, None)
        if action_serializer_class:
            return action_serializer_class
        return super().get_serializer_class()  # type: ignore[misc]  # 宿主 ViewSet 提供基类实现（mixin 模式）
