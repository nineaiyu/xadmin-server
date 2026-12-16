#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""关联字段族：BasePrimaryKeyRelatedField 与搜索 choices 上限缓存。

本体自 common/core/fields.py 平移；对外的既有导入面（common.core.fields）
经该模块再导出保持不变。
"""

from functools import partial
from typing import Any

from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Model
from django.db.models.fields.files import FieldFile
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.relations import MANY_RELATION_KWARGS
from rest_framework.request import Request

from common.core.filter import get_filter_queryset
from common.core.mask import apply_related_output_mask
from common.fields.utils import get_file_absolute_uri
from common.local import get_current_request
from common.settings_contract import kernel_required_setting

#: 多对多预取结果的实例属性前缀：``Prefetch(字段名, to_attr=M2M_PREFETCH_ATTR_PREFIX + 字段名)``。
#: 预取声明在 ``BaseViewSet.optimize_queryset``，读取在 :class:`BaseManyRelatedField`，
#: 两侧共用本常量。
M2M_PREFETCH_ATTR_PREFIX = "_prefetched_"


def attr_get(obj: Any, attr: Any, sp: str = ".") -> Any:
    names = attr.split(sp)

    def func(obj: Any) -> Any:
        for name in names:
            obj = getattr(obj, name)
        return obj

    return func(obj)


_CHOICES_MAX_CACHE: dict[str, Any] = {"value": None, "expires": 0.0}


def get_search_choices_max_count(default: int = 200, ttl: int = 60) -> Any:
    """读取关联列 choices 的行数上限（系统配置 SEARCH_CHOICES_MAX_COUNT）。

    局部导入避免潜在的循环依赖；配置读取失败时退回默认值，绝不让下拉数据影响主流程。
    search-columns / search-fields 会对每个关联字段调用一次，这里做进程内短 TTL 缓存，
    避免把一次 Redis/DB 读放大成 N 次；配置变更最迟 ttl 秒后生效。
    """
    import time

    now = time.monotonic()
    cached = _CHOICES_MAX_CACHE["value"]
    if cached is not None and _CHOICES_MAX_CACHE["expires"] > now:
        return cached
    try:
        from common.core.config import SysConfig

        value = int(SysConfig.SEARCH_CHOICES_MAX_COUNT)
        if value <= 0:
            return default
        _CHOICES_MAX_CACHE["value"] = value
        _CHOICES_MAX_CACHE["expires"] = now + ttl
        return value
    except Exception:  # noqa: BLE001 配置读取失败不缓存，下一次请求自动重试
        return default  # 读取异常不缓存，下一次请求自动重试


class BaseManyRelatedField(serializers.ManyRelatedField):
    """多值关联字段：优先读取 ``to_attr`` 预取结果。

    ``BaseViewSet.optimize_queryset`` 把自动推断的多对多预取从「默认预取」改成
    ``to_attr``：默认预取要为每个对象重建一次关联管理器并绑定结果（20 行 × 3 个
    多对多实测约 1.6ms/请求），``to_attr`` 只做一次 setattr。这里补上对应读取——
    命中则直接用预取列表；未命中（未预取 / 显式声明走默认预取）完全走 DRF 原实现。
    """

    def get_attribute(self, instance: Any) -> Any:
        # 与 DRF 一致：未落库的对象没有任何关联
        if getattr(instance, "pk", None) is not None:
            source = self.source or self.field_name
            if source and "." not in source:
                prefetched = getattr(instance, M2M_PREFETCH_ATTR_PREFIX + source, None)
                if prefetched is not None:
                    return prefetched
        return super().get_attribute(instance)


class BasePrimaryKeyRelatedField(serializers.RelatedField):
    """
    Base class for primary key related fields.
    """

    default_error_messages = {
        "required": _("This field is required."),
        # 行级数据权限为 fail-closed：无授权时取值域整体为空，此处把「缺数据权限」
        # 与「数据真的不存在」一并提示，避免管理员/二开误判数据被删
        "does_not_exist": _(
            'Invalid pk "{pk_value}" - object does not exist, or the current role has no data permission for it'
        ),
        "incorrect_type": _("Incorrect type. Expected pk value, received {data_type}."),
        "queryset_none": _("The query set is empty."),
    }

    def __init__(self, attrs: Any = None, ignore_field_permission: bool = False, **kwargs: Any) -> None:
        """
        :param attrs: 默认为 None，返回默认的 pk， 一般需要自定义
        :param ignore_field_permission: 忽略字段权限控制
        """
        self.attrs = attrs if attrs else ["pk"]
        self.label_format = kwargs.pop("format", None)
        self.input_type = kwargs.pop("input_type", None)
        self.input_type_prefix = kwargs.pop("input_type_prefix", None)
        self.input_type_suffix = kwargs.pop("input_type_suffix", None)
        self.many = kwargs.get("many", False)
        super().__init__(**kwargs)
        self.request: Request = get_current_request()
        self.ignore_field_permission = ignore_field_permission

    def use_pk_only_optimization(self) -> bool:
        return False

    @classmethod
    def many_init(cls, *args: Any, **kwargs: Any) -> Any:
        """``many=True`` 时改用带预取读取钩子的多值字段（参数拆分与 DRF 一致）。"""
        list_kwargs = {"child_relation": cls(*args, **kwargs)}
        for key in kwargs:
            if key in MANY_RELATION_KWARGS:
                list_kwargs[key] = kwargs[key]
        return BaseManyRelatedField(**list_kwargs)

    def __add_request(self) -> None:
        if not self.request:
            self.request = get_current_request()

    def get_queryset(self) -> Any:
        self.__add_request()
        if self.request and self.request.user and self.request.user.is_authenticated:
            return get_filter_queryset(super().get_queryset(), self.request.user)
        return super().get_queryset()

    def display_value(self, instance: Any) -> Any:
        # 用于自定义的choices中value的展示，默认是 str(instance) ，可以通过在model中重写__str__方法，也可以在此方法定义
        return super().display_value(instance)

    def get_choices(self, cutoff: Any = None) -> Any:
        # 用于获取可选
        is_column = getattr(self, "is_column", False)
        queryset = self.get_queryset()
        if queryset is None:
            # Ensure that field.choices returns something sensible
            # even when accessed with a read-only field.
            return [] if is_column else {}

        # 关联列全量序列化 choices 会随关联表增大线性恶化（每次打开表格页都触发），
        # 这里在 queryset 层截断：只序列化上限+1 行，多余的一行仅用于判定是否发生了截断。
        max_count = get_search_choices_max_count()
        if cutoff is not None:
            queryset = queryset[:cutoff]
        elif max_count:
            queryset = queryset[: max_count + 1]

        if is_column:
            result_list: list[Any] = []
            for item in queryset:
                data = self.to_representation(item)
                if isinstance(data, dict):
                    if "pk" in data:
                        data["value"] = data.get("pk")
                else:
                    data = {"value": data, "label": data}
                result_list.append(data)
            result: list[Any] | dict[str, Any] = result_list
        else:
            result_map: dict[str, Any] = {}
            for item in queryset:
                key = self.to_representation(item)
                if isinstance(key, dict):
                    key = key.get("pk")
                result_map[key] = self.display_value(item)
            result = result_map

        if max_count and cutoff is None and len(result) > max_count:
            self.choices_truncated = True
            if isinstance(result, list):
                result = result[:max_count]
            else:
                result = dict(list(result.items())[:max_count])
        return result

    def get_allow_fields(self, value: Any) -> Any:
        self.__add_request()
        if self.attrs is None:  # 默认没写attrs, 返回默认pk
            return self.attrs
        fields = [x.name for x in value._meta.fields]

        if not isinstance(self.attrs, (list, set)):  # 如果存在，且不是列表，则返回所有字段
            self.attrs = fields
        # 非模型字段名只豁免 pk（关联选择器需要主键）；dunder/属性展示字段不再天然绕开字段权限
        extra_fields = set(self.attrs) & {"pk"}

        # 与 BaseModelSerializer.get_allow_fields 保持同一口径：按取值判断而非 hasattr，
        # 避免 request.ignore_field_permission 被显式置为 False 时仍被当作豁免
        if self.ignore_field_permission or getattr(self.request, "ignore_field_permission", False):
            return set(self.attrs)

        allow_fields: list[Any] | set[Any] = []
        if self.request and kernel_required_setting("PERMISSION_FIELD_ENABLED"):
            if hasattr(self.request, "user") and self.request.user and self.request.user.is_superuser:
                allow_fields = self.attrs
            elif hasattr(self.request, "fields"):
                if self.request.fields and isinstance(self.request.fields, dict):
                    allow_fields = self.request.fields.get(value._meta.label_lower, [])
        else:
            allow_fields = self.attrs

        return set(self.attrs) & set(allow_fields) | extra_fields

    def to_representation(self, value: Any) -> Any:
        attrs = self.get_allow_fields(value)
        if not attrs:
            return value.pk
        data = {}
        for attr in attrs:
            # if not hasattr(value, attr):
            #     continue
            # data[attr] = getattr(value, attr)
            try:
                data[attr] = attr_get(value, attr, "__")
            except AttributeError:
                # 属性不存在：该 attr 不输出，其它 attr 照常
                continue
            if isinstance(data[attr], FieldFile):
                data[attr] = get_file_absolute_uri(data[attr], self.request)
            if isinstance(data[attr], partial):
                data[attr] = data[attr]()
        if data:
            # 嵌套输出同样过目标模型的脱敏规则（唯一实现在 common.core.mask）：
            # 关联 attrs 曾整段绕过 identity.userinfo 等规则——加字段即静默泄露。
            # 先掩码再拼 label，避免 label 模板把原文带出来
            data = self._mask_related(data, value)
            if self.label_format:
                try:
                    data["label"] = self.label_format.format(**data)
                except (
                    KeyError,
                    IndexError,
                    ValueError,
                    AttributeError,
                ):  # 使用权限控制的时候，format字段可能不在权限里面
                    data["label"] = data.get("pk")
            else:
                if "label" not in self.attrs:
                    data["label"] = data.get("pk")
        return data

    def _mask_related(self, data: Any, value: Any) -> Any:
        """关联输出掩码：request 懒加载在字段侧，规则应用见 ``common.core.mask``。"""
        self.__add_request()
        return apply_related_output_mask(self, data, value)

    def _get_related_memo(self) -> Any:
        """请求级关联对象缓存。

        导入 R 行 × F 个关联字段时，旧实现每字段每行执行一次 SELECT（超管 R×F 条，
        非超管叠加数据权限最坏 5×R×F 条）。memo 挂在请求级（thread-local request 对象
        属性）上，单次请求生命周期内复用；key 必须含字段维度——不同字段的 queryset
        过滤条件不同，同一 pk 在不同数据权限下不能串用。
        celery 后台导入时 background_task_view_set_job 每分片构造独立任务请求（common/core/task_request.py），
        memo 天然按任务隔离。
        """
        request = None
        # 沿序列化树向上找 context（many=True 时 request 在 ListSerializer.context 上）
        node = self.parent
        while node is not None:
            context = getattr(node, "context", None)
            if isinstance(context, dict) and context.get("request") is not None:
                request = context["request"]
                break
            node = getattr(node, "parent", None)
        if request is None:
            request = self.request
        if request is None:
            return None
        memo = getattr(request, "_related_memo", None)
        if memo is None:
            memo = request._related_memo = {}
        return memo

    def to_internal_value(self, data: Any) -> Any:
        memo = self._get_related_memo()
        if isinstance(data, Model):
            pk = data.pk
        elif not isinstance(data, dict):
            pk = data
        else:
            pk = data.get("id") or data.get("pk") or data.get(self.attrs[0])

        # key 含父序列化器类名 + 字段名：不同序列化器/字段的 queryset 与数据权限
        # 过滤条件不同，同一 pk 不能串用；不能含 id(self)——导入每行都会 clone 字段
        # 实例，用实例 id 会让 memo 完全失效（N 行 N 次 SELECT）。
        parent_name = type(self.parent).__name__ if self.parent is not None else ""
        memo_key = (parent_name, self.field_name, str(pk))
        if memo is not None and memo_key in memo:
            return memo[memo_key]

        # 仅在缓存未命中时才构造 queryset：非超管会在此触发数据权限 SQL，
        # 提前构造会让导入 R 行 × F 字段的权限查询仍是 R×F 次（memo 只能省掉最终 .get()）
        queryset = self.get_queryset()
        if queryset is None:
            return self.fail("queryset_none")

        try:
            if isinstance(data, bool):
                raise TypeError
            obj = queryset.get(pk=pk)
        except ObjectDoesNotExist:
            self.fail("does_not_exist", pk_value=pk)
        except (TypeError, ValueError, DjangoValidationError):
            self.fail("incorrect_type", data_type=type(pk).__name__)

        if memo is not None:
            memo[memo_key] = obj
        return obj

    def get_schema(self) -> Any:
        """
        为 drf-spectacular 提供 OpenAPI schema
        """
        # 获取字段的基本信息
        field_type = "array" if self.many else "object"

        if field_type == "array":
            # 如果是多对多关系
            return {
                "type": "array",
                "items": self._get_openapi_item_schema(),
                "description": getattr(self, "help_text", ""),
                "title": getattr(self, "label", ""),
            }
        else:
            # 如果是一对一关系
            return {
                "type": "object",
                "properties": self._get_openapi_properties_schema(),
                "description": getattr(self, "help_text", ""),
                "title": getattr(self, "label", ""),
            }

    def _get_openapi_item_schema(self) -> Any:
        """
        获取数组项的 OpenAPI schema
        """
        return self._get_openapi_object_schema()

    def _get_openapi_object_schema(self) -> Any:
        """
        获取对象的 OpenAPI schema
        """
        properties = {}

        # 动态分析 attrs 中的属性类型
        for attr in self.attrs:
            # 尝试从 queryset 的 model 中获取字段信息
            field_type = self._infer_field_type(attr)
            properties[attr] = {"type": field_type, "description": f"{attr} field"}

        return {"type": "object", "properties": properties, "required": ["id"] if "id" in self.attrs else []}

    def _infer_field_type(self, attr_name: Any) -> Any:
        """
        智能推断字段类型
        """
        try:
            # 如果有 queryset，尝试从 model 中获取字段信息
            if hasattr(self, "queryset") and self.queryset is not None:
                model = self.queryset.model
                if hasattr(model, "_meta") and hasattr(model._meta, "fields"):
                    field = model._meta.get_field(attr_name)
                    if field:
                        return self._map_django_field_type(field)
        except (FieldDoesNotExist, AttributeError):
            # 字段元数据取用异常：回退启发式判定（非致命）
            pass

        # 如果没有 queryset 或无法获取字段信息，使用启发式规则
        return self._heuristic_field_type(attr_name)

    def _map_django_field_type(self, field: Any) -> str:
        """
        将 Django 字段类型映射到 OpenAPI 类型
        """
        field_type = type(field).__name__

        # 整数类型
        if "Integer" in field_type or "BigInteger" in field_type or "SmallInteger" in field_type:
            return "integer"
        # 浮点数类型
        elif "Float" in field_type or "Decimal" in field_type:
            return "number"
        # 布尔类型
        elif "Boolean" in field_type:
            return "boolean"
        # 日期时间类型
        elif "DateTime" in field_type or "Date" in field_type or "Time" in field_type:
            return "string"
        # 文件类型
        elif "File" in field_type or "Image" in field_type:
            return "string"
        # 其他类型默认为字符串
        else:
            return "string"

    def _heuristic_field_type(self, attr_name: Any) -> str:
        """
        启发式推断字段类型
        """
        # 基于属性名的启发式规则

        if attr_name in ["is_active", "enabled", "visible"] or attr_name.startswith("is_"):
            return "boolean"
        elif attr_name in ["count", "number", "size", "amount"]:
            return "integer"
        elif attr_name in ["price", "rate", "percentage"]:
            return "number"
        else:
            # 默认返回字符串类型
            return "string"

    def _get_openapi_properties_schema(self) -> Any:
        """
        获取对象属性的 OpenAPI schema
        """
        return self._get_openapi_object_schema()["properties"]


class DisplayRelatedField(BasePrimaryKeyRelatedField):
    """对象关联字段展示增强：补充 label（默认 str(instance)）。

    供前端列表/详情/下拉直接可读，避免展示裸外键主键（周期任务页的
    crontab/interval 原先显示 1/2/3 这种数字主键，无法辨认）。
    本体自 task/serializers/task.py 下沉内核（ai / approval 跨 app 引用它的
    先前形态是 ``from task.services import ...``，属越层）；task 侧与
    ``common.core.fields`` 均保留导入面。
    """

    def __init__(self, *args: Any, label_builder: Any = str, **kwargs: Any) -> None:
        self.label_builder = label_builder
        super().__init__(*args, **kwargs)

    def to_representation(self, value: Any) -> Any:
        data = super().to_representation(value)
        if isinstance(data, dict):
            # 基类已把 label 兜底为 pk，这里必须覆盖而非 setdefault，否则 label_builder 永不生效。
            # label 由实例拼出、而 data 已过掩码：用 data 里的掩码值回填 label，
            # 否则 label_builder（如 _username）会把关联对象的原文从 label 带出来。
            data["label"] = self._masked_label(value, data)
        return data

    def _masked_label(self, value: Any, data: Any) -> Any:
        """label 与已掩码的 data 同口径：掩码字段的原文替换为掩码值。"""
        label = self.label_builder(value)
        if not isinstance(label, str):
            return label
        for field in value._meta.concrete_fields:
            raw = getattr(value, field.attname, None)
            masked = data.get(field.name)
            if isinstance(raw, str) and raw and isinstance(masked, str) and masked != raw and raw in label:
                label = label.replace(raw, masked)
        return label
