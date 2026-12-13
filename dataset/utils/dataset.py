#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据集执行服务：白名单校验 + ORM 查询构建 + 数据权限过滤。

安全边界（保存与执行双侧校验，禁原生 SQL）：
- 模型白名单 = ModelLabelField DATA 根节点（与数据权限编辑器同源）；
- 字段白名单 = 对应模型的 DATA 子节点；过滤字段/排序字段/聚合字段同样受限；
- op 白名单固定九种；聚合 metric 限 count/sum/avg，sum/avg 仅数值字段；
- 行级过滤走既有入口 `get_filter_queryset`（fail-closed：无授权 → none()）；
- 输出列叠加浏览者字段权限白名单。
"""

from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db.models import BooleanField, CharField, DateField, DateTimeField, F, TextField
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger
from dataset.utils.columns import (
    annotations_for,
    json_fields_of_bound_model,
    parse_column,
    resolve_columns,
    visible_root_of,
)

logger = get_logger(__name__)

ALLOWED_OPS = ("exact", "in", "gte", "gt", "lte", "lt", "contains", "startswith", "isnull")
ALLOWED_METRICS = ("count", "sum", "avg")
ALLOWED_DATE_TRUNC = ("day", "month")
AGGREGATE_BUCKET_LIMIT = 365
ROW_LIMIT_CAP = 5000
#: 单次 filters 条件数上限：请求级过滤是无状态二分探测的入口，条数不设限时
#: 深度嵌套 / 超长条件列表可放大查询开销（与受控 lookup 的上限同口径）
FILTER_LIMIT = 20
#: 单个 ``in`` 条件的取值个数上限：``in`` 的 SQL 参数按元素线性展开，
#: 上万个取值会把单条 SQL 撑成超长 IN 列表（解析开销与参数上限风险）
FILTER_IN_VALUES_LIMIT = 500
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


def _request_memo(key: Any, loader: Any) -> Any:
    """请求级 memo：白名单与字段权限在同一请求内不变（多卡片同屏只查一次）。

    容器挂在当前请求对象上随请求销毁，跨请求零残留；无请求上下文
    （Celery 定时报表、管理命令、测试直调）不缓存，行为与改造前一致。
    """
    from server.utils import get_current_request

    request = get_current_request()
    if request is None:
        return loader()
    store = getattr(request, "_dataset_whitelist_memo", None)
    if store is None:
        store = {}
        request._dataset_whitelist_memo = store
    if key not in store:
        store[key] = loader()
    return store[key]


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

    return list(_request_memo("available_models", _load))


def available_fields(bound_model: str) -> list[Any]:
    """模型字段白名单：该模型 DATA 节点的子节点字段名（排除 ``*`` 占位子节点）。"""
    from system.models import ModelLabelField

    def _load() -> Any:
        return tuple(
            ModelLabelField.objects.filter(field_type=ModelLabelField.FieldChoices.DATA, parent__name=bound_model)
            .exclude(name="*")
            .values_list("name", flat=True)
        )

    return list(_request_memo(("available_fields", bound_model), _load))


def get_whitelisted_model(bound_model: str) -> Any:
    """白名单校验 + 取模型类；越权模型 raise ValidationError。"""
    if bound_model not in available_models():
        raise ValidationError(_("Model {} is not available for datasets").format(bound_model))
    try:
        return apps.get_model(*bound_model.split(".", 1))
    except (LookupError, ValueError) as exc:
        raise ValidationError(_("Model {} is not available for datasets").format(bound_model)) from exc


def _check_fields(bound_model: str, fields: Any, allow_empty: Any = True) -> None:
    """列清单校验：模型字段（白名单）或 JSON 路径（根字段白名单 + JSONField）。"""
    model = get_whitelisted_model(bound_model)
    whitelist = set(available_fields(bound_model))
    for field in fields or []:
        parse_column(model, field, whitelist)
    if not allow_empty and not fields:
        raise ValidationError(_("Dataset columns cannot be empty"))


#: 仅文本字段支持的匹配类运算符（整数/布尔/日期列上 PostgreSQL 直接报
#: ``operator does not exist``，此前保存成功、执行 500）
TEXT_ONLY_OPS = ("contains", "startswith")


def _filter_values(op: str, value: Any) -> list[Any]:
    """参与类型校验的取值清单（isnull 不取值；in 逐项校验）。"""
    if op == "isnull":
        return []
    if op == "in":
        return list(value or [])
    return [value]


def _check_text_op(spec: Any, op: str, model: Any) -> None:
    if op not in TEXT_ONLY_OPS:
        return
    if spec.is_json:
        if spec.value_type and spec.value_type != "text":
            raise ValidationError(_("Filter op {} requires a text field: {}").format(op, spec.raw))
        return
    field = model._meta.get_field(spec.path)
    if not isinstance(field, (CharField, TextField)):
        raise ValidationError(_("Filter op {} requires a text field: {}").format(op, spec.raw))


def _check_json_values(spec: Any, values: Any) -> None:
    """JSON 路径列按显式类型标注校验取值（|number / |date 的坏值执行期必炸）。"""
    if spec.value_type == "number":
        for item in values:
            if isinstance(item, bool) or item in (None, ""):
                continue
            try:
                float(item)
            except (TypeError, ValueError):
                raise ValidationError(_("Filter value does not match field type: {}").format(item)) from None
    elif spec.value_type == "date":
        from django.utils.dateparse import parse_date

        for item in values:
            if item in (None, ""):
                continue
            if parse_date(str(item)) is None:
                raise ValidationError(_("Filter value does not match field type: {}").format(item))


def _check_model_values(model: Any, spec: Any, op: str, values: Any) -> None:
    field = model._meta.get_field(spec.path)
    for item in values:
        try:
            field.get_prep_value(item)
        except (ValidationError, ValueError, TypeError):
            raise ValidationError(_("Filter value does not match field type: {}").format(item)) from None


def validate_filters(bound_model: str, filters: Any, user_obj: Any = None, strict: bool = False) -> None:
    """filters: [{field, op, value}]；field 在白名单、op 在白名单、op 与字段类型匹配、
    value 能按字段类型转换。

    保存侧与执行侧共用本函数：执行侧同样跑一遍，存量脏配置（本校验上线前保存的）
    会得到可读的 1001，而不是 500。

    ``user_obj``：请求级 filters（execute / aggregate 的 ``filters``）必须传入浏览者，
    字段面与浏览者可见字段（``viewer_visible_fields``）求交——否则无该列字段权限的
    用户可用过滤条件反复二分，推断隐藏列的分布（聚合侧的 fail-closed 口径已按同
    一安全模型处理）。数据集定义内的 filters 是创建者的显式取数范围，保存侧与
    执行侧均不传 user（不随浏览者变化）。
    """
    if not filters:
        return
    if not isinstance(filters, list):
        raise ValidationError(_("Invalid dataset filters"))
    if len(filters) > FILTER_LIMIT:
        raise ValidationError(_("Too many dataset filters (max {})").format(FILTER_LIMIT))
    model = get_whitelisted_model(bound_model)
    whitelist = set(available_fields(bound_model))
    visible = viewer_visible_fields(bound_model, user_obj, strict=strict) if user_obj is not None else None
    for item in filters:
        if not isinstance(item, dict) or not item.get("field") or not item.get("op"):
            raise ValidationError(_("Invalid dataset filters"))
        spec = parse_column(model, item["field"], whitelist)
        if visible is not None and visible_root_of(spec) not in visible:
            raise ValidationError(_("No field permission for {}.{}").format(bound_model, spec.raw))
        if item["op"] not in ALLOWED_OPS:
            raise ValidationError(_("Filter op {} is not allowed").format(item["op"]))
        if item["op"] == "in":
            if not isinstance(item.get("value"), (list, tuple)):
                raise ValidationError(_("Filter op in requires a list value"))
            if len(item["value"]) > FILTER_IN_VALUES_LIMIT:
                raise ValidationError(_("Too many values in filter op in (max {})").format(FILTER_IN_VALUES_LIMIT))
        if item["op"] == "isnull" and not isinstance(item.get("value"), bool):
            raise ValidationError(_("Filter op isnull requires a boolean value"))
        _check_text_op(spec, item["op"], model)
        values = _filter_values(item["op"], item.get("value"))
        if spec.is_json:
            _check_json_values(spec, values)
        else:
            _check_model_values(model, spec, item["op"], values)


def validate_dataset(instance: Any) -> None:
    """保存侧整体校验（模型/列/过滤/排序/limit/config）。"""
    model = get_whitelisted_model(instance.bound_model)
    whitelist = set(available_fields(instance.bound_model))
    _check_fields(instance.bound_model, instance.columns, allow_empty=False)
    validate_filters(instance.bound_model, instance.filters)
    if instance.ordering:
        field = instance.ordering.lstrip("-")
        if field not in (instance.columns or []):
            raise ValidationError(_("Ordering field must be in columns"))
        parse_column(model, field, whitelist)
    if not (0 < int(instance.row_limit) <= ROW_LIMIT_CAP):
        raise ValidationError(_("Row limit must be between 1 and {}").format(ROW_LIMIT_CAP))
    config = instance.config if isinstance(instance.config, dict) else {}
    date_field = str(config.get("date_field") or "")
    if not date_field:
        return
    spec = parse_column(model, date_field, whitelist)
    if spec.is_json:
        # JSON 趋势字段必须带 |date 标注且在 columns 内（与聚合分桶要求同源）
        if spec.value_type != "date":
            raise ValidationError(_("JSON trend field requires |date type: {}").format(spec.raw))
        if spec.raw not in (instance.columns or []):
            raise ValidationError(_("Trend field must be in columns"))
    elif date_field not in whitelist:
        raise ValidationError(_("Field {}.{} is not available for datasets").format(instance.bound_model, date_field))
    else:
        try:
            model_field = model._meta.get_field(spec.raw)
        except Exception:  # noqa: BLE001 历史列失配由 parse_column 兜底
            model_field = None
        if model_field is not None and not isinstance(model_field, (DateField, DateTimeField)):
            raise ValidationError(_("Trend field must be a date or datetime field: {}").format(date_field))


def _group_label(value: Any, model_field: Any = None) -> str:
    """分组名：布尔与枚举码走可读文案（i18n / choices display）；仅 None 落空串。

    直接 ``str(value)`` 会把原始值画进图例：布尔字段出现两个同名「True」、
    枚举码（如性别）只显示裸码「0」。False/0 等合法 falsy 分组值在映射后保留。
    """
    if value is None:
        return ""
    if model_field is not None:
        if isinstance(model_field, BooleanField):
            return str(_("Enabled") if value else _("Disabled"))
        try:
            label = dict(model_field.flatchoices or []).get(value)
        except TypeError:  # 分组值不可哈希（JSON 等复杂类型）→ 回落原始字符串
            label = None
        if label is not None:
            return str(label)
    return str(value)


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


def _check_numeric(model: Any, field: str, whitelist: Any = None) -> Any:
    """sum/avg 取值字段：模型数值字段，或带 ``|number`` 标注的 JSON 路径。"""
    spec = parse_column(model, field, whitelist)
    if spec.is_json:
        if spec.value_type != "number":
            raise ValidationError(_("Field {} is not numeric, cannot aggregate").format(spec.raw))
        return spec
    try:
        model_field = model._meta.get_field(spec.raw)
    except FieldDoesNotExist as exc:
        raise ValidationError(_("Field {} is not available for datasets").format(spec.raw)) from exc
    if model_field.__class__.__name__ not in NUMERIC_FIELD_CLASSES:
        raise ValidationError(_("Field {} is not numeric, cannot aggregate").format(spec.raw))
    return spec


def build_queryset(dataset: Any, user_obj: Any, extra_filters: Any = None) -> Any:
    """执行侧查询构建：白名单复核 → JSON 列注解 → filters → 排序 → 数据权限过滤。

    JSON 路径列统一注解为 ``json_<根>_<键>`` 别名：筛选 / 排序 / 分组全部走别名，
    使 ``|number`` 标注列的比较与聚合作用于 Cast 表达式（跨库语义一致）。
    **filter / ordering 引用到的 JSON 路径同样按需注解**：条件字段不要求出现在
    ``columns`` 里（请求级过滤按维度值取明细时本就如此），缺注解会让
    ``queryset.filter(json_xxx__...)`` 抛 FieldError 变成 500。
    数据权限过滤 fail-closed（无授权 → none()）。

    字段权限收口（P0-04）：
    - 返回的 ``columns`` 按浏览者可见字段（``viewer_visible_fields``）裁剪——
      NL 查数等不经 ``execute_dataset`` 的调用方直接 ``values(*columns)`` 取数，
      不裁剪就把字段权限旁路成「隐藏列原值直读」；``execute_dataset`` 自己的
      再裁剪与本处交集后语义不变；
    - ``extra_filters``（请求级过滤）按浏览者可见字段校验——无字段权限的列
      不得作为过滤条件，否则可用 ``gte/lt`` 二分推断隐藏列分布；
    - ``dataset.filters`` 是创建者的显式取数范围（保存侧与执行侧均不随浏览者
      变化），保持不带 ``user_obj`` 校验。
    """
    model = get_whitelisted_model(dataset.bound_model)
    whitelist = set(available_fields(dataset.bound_model))
    specs = resolve_columns(model, dataset.columns, whitelist)
    strict = str(getattr(dataset, "field_permission_mode", "inherit")) == "strict"
    validate_filters(dataset.bound_model, dataset.filters)
    if extra_filters:
        validate_filters(dataset.bound_model, extra_filters, user_obj=user_obj, strict=strict)

    visible = viewer_visible_fields(dataset.bound_model, user_obj, strict=strict)
    if visible is not None:
        specs = [spec for spec in specs if visible_root_of(spec) in visible]
    if not specs:
        # 无任何可见列：直接空集——values() 无参会退回模型全字段，反而放大暴露面
        return model.objects.none(), model, []

    columns = [spec.raw for spec in specs]
    conditions = list(dataset.filters or []) + list(extra_filters or [])
    condition_specs = [parse_column(model, item["field"], whitelist) for item in conditions]
    ordering_spec = parse_column(model, dataset.ordering.lstrip("-"), whitelist) if dataset.ordering else None
    annotation_specs = [*specs, *condition_specs]
    if ordering_spec is not None:
        annotation_specs.append(ordering_spec)
    # 同一路径在 columns / filters / ordering 里重复出现时按别名去重（dict 天然合并）
    annotations = annotations_for(annotation_specs)
    queryset = model.objects.all()
    if annotations:
        queryset = queryset.annotate(**annotations)
    for item, spec in zip(conditions, condition_specs, strict=True):
        queryset = queryset.filter(**{f"{spec.alias}__{item['op']}": item.get("value")})
    if ordering_spec is not None:
        ordering = str(dataset.ordering)
        descending = ordering.startswith("-")
        alias = ordering_spec.alias
        # 显式 NULLS LAST：PG 对 DESC 默认 NULLS FIRST、sqlite 把 NULL 当最小值排最后，
        # 两侧默认相反（nightly PG 档首轮暴露）。JSON 缺键行的契约是「缺键不参与数值
        # 列」，排序必须与缺省方向解耦；sqlite ≥3.30 起支持 NULLS FIRST/LAST。
        direction = F(alias).desc(nulls_last=True) if descending else F(alias).asc(nulls_last=True)
        queryset = queryset.order_by(direction)
    # 行级数据权限：fail-closed 继承数据权限编译器（无授权 → none()）
    from common.core.filter import get_filter_queryset

    return get_filter_queryset(queryset, user_obj), model, columns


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

    cached = _request_memo(("viewer_visible_fields", bound_model, getattr(user_obj, "pk", None), strict), _load)
    return set(cached) if cached is not None else None


def visible_dataset_queryset(user_obj: Any) -> Any:
    """数据集可见域：``personal`` 仅创建者、``shared`` 全员；超管全量。

    与 ``DatasetViewSet.get_queryset`` 读侧同口径（定义类资源不做行级数据权限
    过滤）。判定单源在 ``dataset.models.visibility``，报表等「引用数据集但不经
    数据集视图取对象」的链路必须复用它，否则只校验存在性就能绑定他人的个人数据集。
    """
    from dataset.models.dataset import Dataset
    from dataset.models.visibility import visible_queryset

    return visible_queryset(Dataset.objects.all(), user_obj)


def dataset_visible_to(user_obj: Any, dataset_pk: Any) -> bool:
    """该用户是否可见指定数据集（保存侧与执行侧共用的 fail-closed 判定）。"""
    if not dataset_pk:
        return False
    return bool(visible_dataset_queryset(user_obj).filter(pk=dataset_pk).exists())


# 执行 / 聚合 / 卡片级布局过滤拆至 dataset_query（仅行数门禁）：经模块级 __getattr__
# 再导出，保持既有 ``from dataset.utils.dataset import execute_dataset`` 调用面
# （实现模块反向依赖本模块的白名单与查询构建，直接 import 会成环）。
_EXECUTION_EXPORTS = ("execute_dataset", "aggregate_dataset", "filter_layout_for_user")

if TYPE_CHECKING:  # 动态再导出对类型检查不可见，显式声明调用面
    from dataset.utils.dataset_query import aggregate_dataset as aggregate_dataset
    from dataset.utils.dataset_query import execute_dataset as execute_dataset
    from dataset.utils.dataset_query import filter_layout_for_user as filter_layout_for_user


def __getattr__(name: Any) -> Any:
    if name in _EXECUTION_EXPORTS:
        from dataset.utils import dataset_query

        return getattr(dataset_query, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
