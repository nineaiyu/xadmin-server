#!/usr/bin/env python
"""字段权限的查询侧作用域：列表筛选 / 排序参数与查询字段元数据按字段可见性收敛。

序列化器只裁剪**输出**（``BaseModelSerializer.get_allow_fields``），列表的筛选参数
（``?phone=138...``）、排序参数（``?ordering=phone``）与 ``search-fields`` 元数据此前
不看字段权限——看不到某列的用户仍可按它过滤 / 排序，借结果集逐位反推字段值。本模块把
「谁能看到哪些字段」同一口径延伸到查询侧：

- 列表查询参数（:func:`trim_request_query_params`，``BaseViewSet.filter_queryset`` 在
  任何后端之前调用）：声明过滤器映射到的模型字段不可见 → 丢弃该参数（含其多控件
  子参数与全部取值）；``ordering`` 逐项丢弃。未映射的过滤器（自定义 / 方法过滤器，
  如 ``spm``）、注解 / 属性等非模型字段与分页等其它参数原样保留。只改写参数、不报
  400——与 DRF 忽略未知过滤参数 / 非法排序字段的既有约定一致；
- 查询字段元数据（:func:`metadata_field_scope`，``SearchFieldsAction``）：
  ``search-fields`` 不再下发不可见字段的筛选项与排序选项，UI 不会提供填了也不生效
  的选项。

可见字段集合（:func:`allowed_field_names`）：有权限点上下文的请求取 ``request.fields``
（精确到接口，与序列化器同源）；没有的（白名单端点）回退 ``user_visible_model_fields``
（用户对该模型可见字段的并集）。超管与字段权限关闭一律不裁剪。
"""

from collections.abc import Callable, Mapping
from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.forms.widgets import MultiWidget
from django_filters.widgets import SuffixedMultiWidget

from common.core.permission_field import user_visible_model_fields
from common.core.serializers import field_permission_enabled

# 显式公开面：内核严格类型口径（no_implicit_reexport）下再导出必须经 __all__ 声明
__all__ = (
    "allowed_field_names",
    "field_out_of_scope",
    "filter_param_names",
    "hidden_filter_params",
    "metadata_field_scope",
    "rewrite_ordering",
    "scope_applies",
    "trim_request_query_params",
    "view_model",
)

#: DRF ``OrderingFilter`` 读取的排序参数名
ORDERING_PARAM = "ordering"


def view_model(view: Any, fallback: Any = None) -> Any:
    """视图的模型（``view.queryset.model``）；无模型视图（内存列表等）回落 ``fallback``。"""
    model = getattr(getattr(view, "queryset", None), "model", None)
    return fallback if model is None else model


def scope_applies(request: Any) -> bool:
    """字段权限是否约束本次请求的筛选 / 排序参数。

    以下情形不约束：总开关关闭；请求级豁免 ``request.ignore_field_permission``
    （超管 / 白名单 URL——这类请求的输出本就不裁剪字段，筛选面没有可保护的对象；
    收敛反而会废掉白名单列表端点的筛选，如「我的视图」的 ``?page_key=``）；未登录
    （匿名端点没有「按用户」的字段授权）；超管。
    """
    if not field_permission_enabled():
        return False
    if getattr(request, "ignore_field_permission", False):
        return False
    user = getattr(request, "user", None)
    if user is None or getattr(user, "is_superuser", False):
        return False
    return bool(getattr(user, "is_authenticated", False))


def _output_ignores_field_permission(view: Any) -> bool:
    """列表输出是否整体豁免字段权限（序列化器声明 ``ignore_field_permission = True``）。

    这类视图的字段面不按角色字段白名单裁剪（数据集域自管可见字段、个人通知、填报 JSON
    载荷等）：筛选参数与筛选元数据同样不裁剪——否则普通用户在这些未配置字段白名单的
    接口上连声明过滤器都会被静默丢弃（如动态表单提交的 ``?filter_data=``）。
    """
    serializer_class = getattr(view, "list_serializer_class", None)
    if serializer_class is None:
        getter = getattr(view, "get_serializer_class", None)
        if callable(getter):
            try:
                serializer_class = getter()
            except Exception:  # noqa: BLE001 自定义 get_serializer_class 依赖请求上下文时放弃判定
                serializer_class = None
    if serializer_class is None:
        serializer_class = getattr(view, "serializer_class", None)
    return bool(getattr(serializer_class, "ignore_field_permission", False))


def allowed_field_names(request: Any, model_label: str) -> set[str] | None:
    """用户对某模型的可见字段名集合；``None`` = 不裁剪（仅超管）。

    ``request.fields`` 已装载（字典，含空字典）时取其中该模型的白名单：与序列化器
    ``get_allow_fields`` 同源同口径——空字典 = 本端点一条白名单都没有，序列化器输出
    零字段（fail-closed），筛选面同样按空集收敛。只有没有权限点上下文、白名单放行的
    请求（``request.fields`` 未装载，如 search-fields 自身）才回退为用户对该模型可见
    字段的并集（跨其全部权限点，未配置即空集）。
    """
    fields = getattr(request, "fields", None)
    if isinstance(fields, dict):
        return set(fields.get(model_label) or ())
    return user_visible_model_fields(getattr(request, "user", None), model_label)


def field_out_of_scope(model: Any, field_name: str, allowed: set[str] | None) -> bool:
    """字段的根段是否为「真实模型字段且不在可见集合内」。

    - ``allowed is None``（不裁剪）恒为 ``False``；
    - 取 ``__`` 前的根段判定：``name__icontains`` / ``author__name`` 归属根字段；
    - ``pk`` 是主键别名而非真实字段名：白名单写 ``pk`` 或主键真实名（如 ``id``）均
      视为可见（序列化器输出 ``pk`` 列，字段标签树两种写法都可能出现），反向同理；
    - 根段不是真实模型字段（注解 / 属性 / 自定义方法过滤器的 ``spm``）不在字段权限
      收敛面内，原样保留。
    """
    if allowed is None:
        return False
    root = field_name.partition("__")[0]
    pk_name = model._meta.pk.name
    if root == "pk" or root == pk_name:
        return not ({"pk", pk_name} & allowed)
    try:
        model._meta.get_field(root)
    except FieldDoesNotExist:
        return False
    return root not in allowed


def filter_param_names(name: str, filter_obj: Any) -> list[str]:
    """声明过滤器在查询串里实际绑定的参数名：本体 + 多控件子参数。

    django-filter 的区间过滤器（``RangeFilter`` → ``<name>_min/_max``、
    ``DateTimeFromToRangeFilter`` → ``<name>_after/_before``）经带后缀的多控件绑定
    参数——过滤器名本身不出现在查询串里，只按本体名匹配会漏掉它们。
    """
    names = [name]
    widget = getattr(getattr(filter_obj, "field", None), "widget", None)
    if isinstance(widget, SuffixedMultiWidget):
        names.extend(str(widget.suffixed(name, suffix)) for suffix in widget.suffixes)
    elif isinstance(widget, MultiWidget):
        names.extend(f"{name}_{index}" for index in range(len(widget.widgets)))
    return names


def _declared_filter(name: str, base_filters: Mapping[str, Any]) -> Any:
    """查询参数对应的声明过滤器：本体命中，或命中其多控件子参数；都不命中返回 None。"""
    filter_obj = base_filters.get(name)
    if filter_obj is not None:
        return filter_obj
    root, separator, suffix = name.rpartition("_")
    if not (separator and suffix):
        return None
    candidate = base_filters.get(root)
    if candidate is not None and name in filter_param_names(root, candidate):
        return candidate
    return None


def hidden_filter_params(
    params: Mapping[str, Any], filterset_class: Any, model: Any, allowed: set[str] | None
) -> list[str]:
    """查询串中映射到「不可见模型字段」的过滤器参数名。

    只看 ``filterset_class.base_filters``（类定义时固化的声明面；``get_filters()`` 每次
    重建全部生成过滤器，热路径不调用）。遍历查询参数而非声明面——参数通常远少于声明
    过滤器。不在声明面的参数（分页 / 自定义参数）不属于过滤器，不返回。
    """
    if allowed is None:
        return []
    base_filters: Mapping[str, Any] = getattr(filterset_class, "base_filters", None) or {}
    hidden: list[str] = []
    for name in params:
        filter_obj = _declared_filter(name, base_filters)
        if filter_obj is None:
            continue
        field_name = str(getattr(filter_obj, "field_name", "") or "")
        if field_out_of_scope(model, field_name, allowed):
            hidden.append(name)
    return hidden


def rewrite_ordering(raw: str, model: Any, allowed: set[str] | None) -> str | None:
    """按字段可见性改写 ``ordering`` 串（与过滤同一判定：根段不可见即丢弃）。

    逗号分隔逐项判定，可见项保留、不可见项丢弃。返回 ``None`` 表示无需改写；空串表示
    全部不可见（调用方把整个参数移除，回落模型默认序）。
    """
    if allowed is None:
        return None
    terms = [term.strip() for term in raw.split(",")]
    kept = [
        term for term in terms if not field_out_of_scope(model, term[1:] if term.startswith("-") else term, allowed)
    ]
    if len(kept) == len(terms):
        return None
    return ",".join(kept)


def trim_request_query_params(view: Any, request: Any, queryset: Any = None) -> None:
    """列表查询参数按字段可见性收敛（``BaseViewSet.filter_queryset`` 入口，先于任何后端）。

    不满足条件时零开销返回：视图声明 ``ignore_field_scope``、字段权限不约束本请求
    （:func:`scope_applies`）、视图无 ``filterset_class`` 或无模型。有参数需要丢弃时才
    复制一份可变 ``GET`` 改写后回写 ``request._request.GET``（DRF ``request.query_params``
    读的正是它，各过滤后端 / 排序后端 / 分页读到的即收敛后的参数）；其余参数原样
    保留，不返回 400。
    """
    if (
        getattr(view, "ignore_field_scope", False)
        or not scope_applies(request)
        or _output_ignores_field_permission(view)
    ):
        return
    filterset_class = getattr(view, "filterset_class", None)
    if filterset_class is None:
        return
    model = view_model(view, getattr(queryset, "model", None))
    params = getattr(request, "query_params", None)
    if model is None or params is None:
        return
    allowed = allowed_field_names(request, str(model._meta.label_lower))
    if allowed is None:
        return
    dropped = hidden_filter_params(params, filterset_class, model, allowed)
    # 排序参数已被当作隐藏过滤器整体丢弃时（过滤器名恰为 ordering）不再二次改写
    ordering = params.get(ORDERING_PARAM) if ORDERING_PARAM not in dropped else None
    rewritten = rewrite_ordering(ordering, model, allowed) if ordering else None
    if not dropped and rewritten is None:
        return  # 无变化：不复制、不改写
    trimmed = params.copy()  # QueryDict.copy() 是可变副本，原参数对象不动
    for name in dropped:
        del trimmed[name]
    if rewritten is not None:
        if rewritten:
            trimmed[ORDERING_PARAM] = rewritten
        else:
            del trimmed[ORDERING_PARAM]
    # Django 的 ``GET`` 是 cached_property（非数据描述符），实例赋值即生效；WSGI / ASGI 同款
    http_request = request._request if getattr(request, "_request", None) is not None else request
    http_request.GET = trimmed


def _never_hidden(field_name: str) -> bool:
    return False


def metadata_field_scope(view: Any, request: Any, fallback_model: Any = None) -> Callable[[str], bool]:
    """查询字段元数据（``search-fields``）的「字段是否不可见」判定器。

    与 :func:`scope_applies` 的差别：**不看** ``request.ignore_field_permission``。该端点对
    所有登录用户白名单放行（``PERMISSION_WHITE_URL``），豁免标记说的是「本端点自身输出
    不裁剪」；而它下发的是另一个接口（列表）的筛选面，仍须按用户字段授权裁剪——否则
    UI 会把用户填了也不生效（列表侧已丢弃）的隐藏字段筛选项渲染出来。

    不裁剪时（字段权限关闭 / 超管 / 未登录 / 无模型）返回恒 ``False`` 的判定器。
    """
    if not field_permission_enabled() or _output_ignores_field_permission(view):
        return _never_hidden
    user = getattr(request, "user", None)
    if user is None or getattr(user, "is_superuser", False) or not getattr(user, "is_authenticated", False):
        return _never_hidden
    model = view_model(view, fallback_model)
    if model is None:
        return _never_hidden
    allowed = allowed_field_names(request, str(model._meta.label_lower))
    if allowed is None:
        return _never_hidden
    return lambda field_name: field_out_of_scope(model, field_name, allowed)
