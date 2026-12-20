#!/usr/bin/env python
# -*- coding:utf-8 -*-
# project : xadmin-server
# filename : serializers
# author : ly_13
# date : 12/21/2023
import asyncio
import os
from collections.abc import Iterator
from inspect import isfunction
from typing import Any

from django.db.models import QuerySet
from django.db.models.fields import NOT_PROVIDED
from rest_framework.fields import empty, get_attribute
from rest_framework.request import Request
from rest_framework.serializers import ModelSerializer

from common.contracts import apply_grant_fields
from common.core.fields import BasePrimaryKeyRelatedField as BasePrimaryKeyRelatedField
from common.core.fields import LabeledChoiceField
from common.core.mask import apply_mask as apply_mask
from common.core.mask import apply_output_mask, field_source_map, mask_exempt
from common.core.mask import get_mask_rules as get_mask_rules
from common.local import get_current_request
from common.settings_contract import kernel_required_setting
from common.utils import get_logger

logger = get_logger(__name__)


def field_permission_enabled() -> bool:
    """字段权限总开关（序列化字段收窄 / 预取推断共用同一契约读取）。"""
    return bool(kernel_required_setting("PERMISSION_FIELD_ENABLED"))


def _running_in_event_loop() -> bool:
    """当前线程是否存在运行中的事件循环（与 Django async_unsafe 的判定同款）。

    事件循环线程内不能做同步 DB 访问；asgiref 线程敏感执行器（同步视图的实际执行处、
    管理命令、WSGI 线程）没有运行中的事件循环，不受影响。
    """
    if os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE"):
        return False
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class BaseModelSerializer(ModelSerializer):
    serializer_related_field = BasePrimaryKeyRelatedField
    serializer_choice_field = LabeledChoiceField
    ignore_field_permission = False  # 忽略字段权限
    # 行级归属守卫开关：声明为 True 的序列化器在输出中注入 is_owner
    # （当前访问者是 creator 或超管），前端行内按钮按其显隐；与各域写守卫
    # （非 creator 修改返回 1003）同一口径。按域显式开启——守卫落在哪个域，
    # 标记就下发到哪个域，避免无守卫语义的接口让前端误藏按钮。
    row_owner_guard = False

    class Meta:
        model: Any = None
        table_fields: list[Any] = []  # 用于控制前端table的字段展示
        tabs: list[Any] = []

    def get_field_names(self, declared_fields: Any, info: Any) -> Any:
        """将默认的id字段 转换为 pk，并并入 Meta.tabs 声明的分组字段。

        tabs 字段在实例级合并，而不是改写类级 ``Meta.fields``：``Meta`` 是类属性，
        就地追加会随实例化次数不断膨胀，且只对"下一次"实例化生效（首次实例化丢字段）。
        """
        meta = getattr(self, "Meta", None)
        tabs = getattr(meta, "tabs", None)
        base_fields = getattr(meta, "fields", None)
        if tabs and base_fields not in (None, "__all__"):
            tab_names = list(self.get_fields_from_tabs(tabs))
            # 子类把 tabs 内字段收窄为只读（如列表序列化器覆盖 name）时，该字段不在
            # Meta.fields，而 DRF 的 declared-field 断言先于 tabs 合并执行。这里只把
            # 「已由 tabs 覆盖」的声明字段从断言输入中剔除，随后统一并入返回清单：
            # 既不就地改写类级 Meta.fields（旧实现会永久污染所有实例），也不复制
            # DRF 的断言逻辑。
            covered = set(tab_names)
            declared_for_check = {name: value for name, value in declared_fields.items() if name not in covered}
            fields = list(super().get_field_names(declared_for_check, info))
            if "id" in fields:
                fields = ["pk"] + [f for f in fields if f != "id"]
            for name in tab_names:
                if name not in fields:
                    fields.append(name)
            return fields
        fields = list(super().get_field_names(declared_fields, info))
        if "id" in fields:
            fields = ["pk"] + [f for f in fields if f != "id"]
        return fields

    def get_value(self, dictionary: Any) -> Any:
        # We override the default field access in order to support
        # nested HTML forms.
        # 下面两行注释是因为已经在前面处理过form-data，这里无需再次处理
        # if html.is_html_input(dictionary):
        #     return html.parse_html_dict(dictionary, prefix=self.field_name) or empty
        return dictionary.get(self.field_name, empty)

    def get_allow_fields(self, fields: Any, ignore_field_permission: Any) -> Any:
        """
        self.fields: 默认定义的字段
        fields: 需要展示的字段
        allow_fields: 字段权限允许的字段
        """
        _fields = set(self.fields)
        if fields is None:
            fields = _fields

        if (
            self.ignore_field_permission
            or ignore_field_permission
            or getattr(self.request, "ignore_field_permission", False)
        ):
            return self._converge_grant_fields(set(fields) & _fields)

        allow_fields: list[Any] | set[Any] = []
        # 取角色-菜单维度的字段白名单（request.fields[模型]）；**未配置 = 零字段**
        # （fail-closed，接口输出空对象，而非"未配置即全字段"）——漏配字段权限会被
        # 静默裁空，故审计面把「角色有权限点无字段权限」列为告警
        # （system/services/permission_sync/audit.py::audit_field_permissions）。
        if self.request and field_permission_enabled() and not self.ignore_field_permission:
            if hasattr(self.request, "user") and self.request.user and self.request.user.is_superuser:
                allow_fields = _fields
            elif hasattr(self.request, "fields"):
                if self.request.fields and isinstance(self.request.fields, dict):
                    allow_fields = self.request.fields.get(self.Meta.model._meta.label_lower, [])
        else:
            allow_fields = _fields

        return self._converge_grant_fields(set(fields) & _fields & set(allow_fields))

    def _converge_grant_fields(self, allowed: Any) -> Any:
        """应用字段级授权收敛。

        约束挂在凭证（应用）维度：**穿透字段权限豁免**（超管 / 白名单 URL /
        字段权限开关关闭时同样收敛），未配置应用授权时原样返回。
        """
        if not self.request:
            return allowed
        return apply_grant_fields(self.request, self.Meta.model._meta.label_lower, allowed)

    def __init__(
        self,
        instance: Any = None,
        data: Any = empty,
        fields: Any = None,
        ignore_field_permission: bool = False,
        **kwargs: Any,
    ) -> None:
        """
        :param instance:
        :param data:
        :param request: Request 对象
        :param fields: 序列化展示的字段， 默认定义的全部字段
        :param ignore_field_permission: 忽略字段权限控制
        """
        super().__init__(instance, data, **kwargs)
        self.request: Request = get_current_request()
        # 先记录显式豁免参数：无请求/事件循环分支也要用它决定是否 fail-closed
        self.ignore_field_permission = self.ignore_field_permission or ignore_field_permission
        if self.request is None:
            # 无请求上下文无法判定角色字段权限：输出 fail-closed（内部导出等需要
            # 全字段的调用方必须显式传 ``ignore_field_permission=True``）；不裁
            # ``self.fields``——写入校验与关联字段推断仍需完整字段表。
            if not self.ignore_field_permission and field_permission_enabled():
                logger.warning(
                    "serializer without request context; field permission fail-closed: %s", type(self).__name__
                )
            return
        # 事件循环线程内不做字段收敛：ASGI 下 URLconf 首次加载发生在事件循环线程，
        # 而声明式嵌套序列化器（字段在类体实例化）与 @extend_schema 响应里的 schema
        # 序列化器会在**导入期**实例化——此处继续绑定字段会触发字典字段解析（事件循环
        # 线程内的同步 DB 读取被 Django 拦截并降级），且导入期实例的字段收敛没有请求
        # 语义（request 恰为"正在加载 URLconf 的那个请求"）。请求线程内的实例会按当次
        # 请求 deepcopy 重做绑定与收敛，输出口径不受影响。
        if _running_in_event_loop():
            return
        allowed = self.get_allow_fields(fields, ignore_field_permission)
        for field_name in set(self.fields) - allowed:
            self.fields.pop(field_name)
        self._apply_readonly_fields()

    def _apply_readonly_fields(self) -> None:
        """字段只读分级：可见但只读字段的写侧按 DRF ``read_only`` 处理（提交值被忽略）。

        只读集合来自 ``request.readonly_fields``（与 ``request.fields`` 同一权限点上下文
        装载），始终叠加在可见白名单之上：不在白名单内的字段已被裁掉、不产出。超管 /
        白名单 / 字段权限关闭 / ``ignore_field_permission`` 与字段白名单同口径豁免。
        """
        if not field_permission_enabled() or self.ignore_field_permission:
            return
        request = self.request
        if request is None or getattr(request, "ignore_field_permission", False):
            return
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_superuser", False):
            return
        readonly_map = getattr(request, "readonly_fields", None)
        if not isinstance(readonly_map, dict):
            return
        model = getattr(getattr(self, "Meta", None), "model", None)
        if model is None:
            return
        readonly = readonly_map.get(model._meta.label_lower) or ()
        for field_name in set(self.fields) & set(readonly):
            self.fields[field_name].read_only = True

    @staticmethod
    def get_fields_from_tabs(tabs: list[Any]) -> list[str]:
        seen = set()
        result = []
        for tab in tabs:
            for field in tab.fields:
                if field not in seen:
                    seen.add(field)
                    result.append(field)
        return result

    def get_page_instances(self, default: Any = None) -> Any:
        """
        获取当前正在序列化的整页对象列表（many=True 时为分页结果），供 SerializerMethodField
        做整页批量查询；整页对象与当前对象类型不一致（嵌套序列化场景）或单对象序列化时，
        退化为 [default]，保持与逐对象查询相同的行为。
        """
        instances = getattr(getattr(self, "parent", None), "instance", None)
        if (
            isinstance(instances, (list, tuple))
            and instances
            and all(isinstance(instance, default.__class__) for instance in instances)
        ):
            return instances
        return [default] if default is not None else []

    def build_standard_field(self, field_name: Any, model_field: Any) -> Any:
        field_class, field_kwargs = super().build_standard_field(field_name, model_field)
        default = getattr(model_field, "default", NOT_PROVIDED)
        if default != NOT_PROVIDED:
            # 将model中的默认值同步到序列化中
            if isfunction(default):
                default = default()
            field_kwargs.setdefault("default", default)
        return field_class, field_kwargs

    def _iter_upload_file_fields(self, validated_data: Any) -> Iterator[tuple[str, Any, bool]]:
        """产出 ``(字段名, 值, 是否多值)``：仅限关联 ``file.UploadFile`` 的字段。

        create / update 共用同一份关联文件识别逻辑，避免两处判定条件各自漂移。
        """
        for field in self.Meta.model._meta.get_fields():
            if not (field.is_relation and field.related_model._meta.label == "file.UploadFile"):
                continue
            if field.name not in validated_data:
                continue
            file_data = validated_data[field.name]
            yield field.name, file_data, isinstance(file_data, (list, QuerySet))

    @staticmethod
    def _mark_upload_files_used(file_objs: Any) -> None:
        """新关联的文件由临时态转正式态（未被引用的临时文件会被清理任务回收）。"""
        for file_obj in file_objs:
            file_obj.is_tmp = False
            file_obj.save(update_fields=["is_tmp"])

    def create(self, validated_data: Any) -> Any:
        n_file_objs: list[Any] = []
        for _name, file_data, many in self._iter_upload_file_fields(validated_data):
            if many:
                n_file_objs.extend(file_data or [])
            elif file_data is not None:
                # 可空外键允许显式传 null（清空附件），临时态标记只针对真实文件
                n_file_objs.append(file_data)

        result = super().create(validated_data)
        self._mark_upload_files_used(n_file_objs)
        return result

    def update(self, instance: Any, validated_data: Any) -> Any:
        n_file_objs: list[Any] = []
        d_file_objs: list[Any] = []
        for name, file_data, many in self._iter_upload_file_fields(validated_data):
            if many:
                # 关联实例各取一次，避免原来 set(...all()) 两次触发同一查询
                # 显式传 null / 空数组 = 清空附件
                old_file_objs = set(getattr(instance, name).all())
                new_file_objs = set(file_data or [])
                d_file_objs.extend(old_file_objs - new_file_objs)
                n_file_objs.extend(new_file_objs - old_file_objs)
            else:
                o_file_obj = getattr(instance, name)
                n_file_obj = file_data
                # 可空外键两侧都可能为 None（清空附件 / 原本就为空），不能直接取 pk
                if (o_file_obj.pk if o_file_obj else None) != (n_file_obj.pk if n_file_obj else None):
                    if o_file_obj:
                        d_file_objs.append(o_file_obj)
                    if n_file_obj:
                        n_file_objs.append(n_file_obj)

        result = super().update(instance, validated_data)
        for d_file in d_file_objs:
            d_file.delete()
        self._mark_upload_files_used(n_file_objs)
        return result

    def _mask_exempt(self, request: Any, user: Any, model: Any = None) -> Any:
        """脱敏豁免判定：委托统一入口（``common.core.mask.mask_exempt``）。

        保留此方法名：既有测试/子类按序列化器口径调用它。
        """
        return mask_exempt(request, user, model, ignore_field_permission=self.ignore_field_permission)

    def _inject_row_ownership(self, ret: Any, instance: Any, user: Any) -> None:
        """行级归属标记（is_owner）注入：仅 ``row_owner_guard`` 开启的域生效。"""
        if not self.row_owner_guard or not ret or instance is None:
            return
        creator_id = getattr(instance, "creator_id", None)
        if creator_id is None:
            return
        ret["is_owner"] = bool(user is not None and (getattr(user, "is_superuser", False) or creator_id == user.pk))

    def to_representation(self, instance: Any) -> Any:
        """字段级数据脱敏钩子：列表/详情/导出同一条输出链路统一掩码。

        掩码与豁免口径集中在 ``common.core.mask.apply_output_mask``（与关联字段、
        全局搜索共用同一实现）；只脱敏输出，写入不受影响（写入侧的掩码回写守护
        在 to_internal_value）。

        无请求上下文时输出 fail-closed：无法判定角色字段权限，返回空对象而不是
        全字段（内核承诺「未配置 = 零字段」）；显式 ``ignore_field_permission`` 放行。
        """
        if not self.ignore_field_permission and field_permission_enabled():
            # 根序列化器无请求上下文 → fail-closed；声明式嵌套序列化器跟随根请求
            # （嵌套实例在类体创建、自身没有 request，但只要祖先链上有请求就属可信输出）
            if not self._has_request_context():
                return {}
            if _running_in_event_loop() and getattr(self, "parent", None) is None:
                return {}
        ret = super().to_representation(instance)
        model = getattr(getattr(self, "Meta", None), "model", None)
        request = self.request
        if model is None or request is None:
            return ret
        user = getattr(request, "user", None)
        self._inject_row_ownership(ret, instance, user)
        # 输出键是序列化器字段名，规则按模型字段声明：带上 source 链才能命中
        # 改名（source="phone"）与点号 source（a.b）的字段，否则规则静默失效。
        # 字段表在本实例生命周期内不变：整页序列化时逐行重建这张映射是纯浪费
        # （列表页 20 行 × 每行 20+ 字段的 getattr），按实例缓存一次。
        source_map = getattr(self, "_output_source_map", None)
        if source_map is None:
            source_map = field_source_map(self.fields)
            self._output_source_map = source_map
        return apply_output_mask(ret, request, user, model, self.ignore_field_permission, source_map=source_map)

    def _has_request_context(self) -> bool:
        """自身或祖先序列化器链上是否有请求上下文。"""
        node: Any = self
        while node is not None:
            if getattr(node, "request", None) is not None:
                return True
            node = getattr(node, "parent", None)
        return False

    def to_internal_value(self, data: Any) -> Any:
        """写入侧统一入口：丢弃「掩码回写」的字段值（数据完整性守护）。

        编辑弹窗的初始值来自被掩码的输出，用户未修改该字段时会把 ``138******78``
        原样提交；这里与库内原文比对（等于原文的掩码结果则丢弃），避免原文被掩码串
        覆盖（不可逆）。真正的改动（提交值 != 掩码结果）照常写入。
        """
        ret = super().to_internal_value(data)
        self._drop_masked_writeback(ret)
        return ret

    def _drop_masked_writeback(self, ret: Any) -> None:
        instance = self.instance
        model = getattr(getattr(self, "Meta", None), "model", None)
        if instance is None or not ret or model is None:
            return
        rules = get_mask_rules(model._meta.label_lower)
        if not rules:
            return
        from common.core.mask import field_rule_matches, mask_role_pks

        role_pks = mask_role_pks(self.request, getattr(self.request, "user", None))
        for name, field in self.fields.items():
            attrs = tuple(getattr(field, "source_attrs", ()) or ())
            if not attrs or attrs == ("*",):
                continue
            # 点号 source 在已校验数据里是嵌套 dict（DRF set_value），按属性链逐段定位
            chain = _validated_chain(ret, attrs)
            if chain is None:
                continue
            # 与输出脱敏同源：按 sort + 角色命中选规则，并按 source 链还原裸字段名
            # （字段改名 / 点号 source 时输出键与模型字段名不一致，按输出键匹配会漏）
            rule = next(
                (
                    item
                    for item in rules
                    if field_rule_matches(item.get("field"), name, attrs)
                    and (not item.get("roles") or bool(role_pks & set(item["roles"])))
                ),
                None,
            )
            incoming = chain[-1][0][chain[-1][1]]
            if rule is None or not isinstance(incoming, str) or not incoming:
                continue
            try:
                # get_attribute 走 DRF 的 source 口径：点号路径与列表下标都能取到
                original = get_attribute(instance, list(attrs))
            except (AttributeError, KeyError, TypeError):
                # 中间关联为空（如 a.b 的 a 未设置）：无从比对，交给正常写入
                continue
            if not isinstance(original, str) or not original or incoming == original:
                continue
            if incoming == apply_mask(original, rule):
                chain[-1][0].pop(chain[-1][1], None)
                # 叶子被丢弃后清理空父容器：残留 {"a": {}} 会让 FK/关联赋值报类型错误
                for parent, key in reversed(chain[:-1]):
                    if parent[key]:
                        break
                    parent.pop(key, None)
                logger.warning("drop masked write-back value. model:%s field:%s", model._meta.label_lower, name)


def _validated_chain(data: Any, attrs: tuple[str, ...]) -> Any:
    """按 source 属性链在已校验数据里逐段下钻，返回 ``[(容器, 键), ...]``；中途缺失返回 None。

    DRF 的 ``set_value`` 把 ``a.b`` 写成嵌套 dict，扁平 source 即 ``[(ret, "a")]``；
    掩码回写守护据此拿到实际提交值，并在丢弃叶子后按同一路径清理空父容器。
    """
    chain = []
    node = data
    for attr in attrs:
        if not isinstance(node, dict) or attr not in node:
            return None
        chain.append((node, attr))
        node = node[attr]
    return chain


class TabsColumn:
    def __init__(self, label: str, fields: list[str]) -> None:
        self.label = label
        self.fields = fields

    def __str__(self) -> Any:
        return {"label": self.label, "fields": self.fields}
