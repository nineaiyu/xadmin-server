#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""CRUD 五个基础 Action：Create / Detail / List / Destroy / Update。

统一将 DRF 原生响应包装为 ApiResponse。拆分自 modelset.py。
"""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import mixins

from common.core.response import ApiResponse
from common.local import get_current_request
from common.utils import get_logger

logger = get_logger(__name__)


class CreateAction(mixins.CreateModelMixin):
    def create(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """添加{cls}数据"""
        data = super().create(request, *args, **kwargs).data
        return ApiResponse(data=data)


class DetailAction(mixins.RetrieveModelMixin):
    def retrieve(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """获取{cls}的详情"""
        data = super().retrieve(request, *args, **kwargs).data
        return ApiResponse(data=data)


class ListAction(mixins.ListModelMixin):
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """获取{cls}的列表"""
        data = super().list(request, *args, **kwargs).data
        if isinstance(data, dict) and request.query_params.get("with_meta", "").lower() in ("1", "true", "yes"):
            # 按 with_meta=1 内联元数据，页面首开把
            # list / search-columns / search-fields 三个请求合并为一个
            self.inline_metadata(request, data)
        return ApiResponse(data=data)

    def inline_metadata(self, request: Any, data: dict[str, Any]) -> None:
        """将 search-columns / search-fields 载荷内联进列表响应。

        两段载荷各自是独立缓存键，这里用一次 MGET 取回（单请求少一次 Redis 往返）；
        未命中的段回落到各自的 action，`?no_cache=1` 旁路、单飞重建与失败降级语义不变。

        仅在视图集混入了对应元数据 Action 时生效；单段元数据构建失败只记录日志并降级省略，
        绝不影响列表本身。
        """
        from common.core.modelset.metadata import metadata_cache_bypass, metadata_cache_key
        from common.core.modelset.metadata_cache import read_payloads

        segments = {
            action_name: metadata_cache_key(self, action_name, request)
            for action_name in ("search_columns", "search_fields")
            if getattr(self, action_name, None) is not None
        }
        if not segments:
            return
        hit = {} if metadata_cache_bypass(request) else read_payloads(segments.values())
        for action_name, cache_key in segments.items():
            payload = hit.get(cache_key)
            if payload is None:
                payload = self._evaluate_metadata_action(action_name, request)
            if payload is not None:
                data[action_name] = payload

    def _evaluate_metadata_action(self, action_name: str, request: Any) -> Any:
        """按 action 名求值单段元数据，返回其 ``data`` 载荷（构建失败返回 None）。

        元数据必须按自身 action 名求值：get_serializer_class 以
        `{action}_serializer_class` 派发，list 请求下不改写会命中
        list_serializer_class。列表序列化器的 read_only 口径与表单不同
        （如角色页 menu 只读 → 表单列缺失，前端新增/编辑弹层报错），
        内联载荷必须与独立元数据接口完全一致。finally 复位，
        异常路径也不影响同一实例的后续调用（视图实例与请求同生命周期）。
        """
        original_action = getattr(self, "action", None)
        self.action = action_name
        try:
            result = getattr(self, action_name)(request)
            return result.data.get("data")
        except Exception as e:  # noqa: BLE001 内联元数据构建失败按无元数据降级
            logger.warning(f"inline metadata {action_name} failed on {self.__class__.__name__}: {e}")
            return None
        finally:
            if original_action is not None:
                self.action = original_action


class DestroyAction(mixins.DestroyModelMixin):
    def destroy(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """删除{cls}数据"""
        instance = self.get_object()
        self.perform_destroy(instance)
        return ApiResponse()


class UpdateAction(mixins.UpdateModelMixin):
    # diff 中忽略的审计/时间字段
    #: 字段级审计 diff 的忽略面：时间戳/主键之外，凭据字段也不进变更历史——
    #: 审计只需证明「改过」，复制哈希/密文会把操作日志变成第二份凭据存储。
    AUDIT_DIFF_IGNORED_FIELDS = {
        "created_time",
        "updated_time",
        "date_changed",
        "pk",
        "id",
        "password",
        "otp_secret_key",
    }

    def update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """整体更新{cls}信息"""
        old_values = self._audit_diff_old_values(kwargs.get("pk"))
        data = super().update(request, *args, **kwargs).data
        if old_values is not None:
            self._stash_audit_changes(old_values)
        return ApiResponse(data=data)

    def _audit_diff_old_values(self, pk: Any) -> Any:
        """AUDIT_DIFF_MODELS 白名单模型的 update 路径，取更新前快照用于计算 diff。

        白名单为空（默认）时零开销直接返回；命中白名单的更新额外产生最多 4 次
        实例查询（更新前标量快照 + M2M 快照实例 + 更新后回读 + M2M 再快照实例，
        各 M2M 字段另有 1 次 values_list），按需开启。白名单走 SysConfig.AUDIT_DIFF_MODELS
        （系统配置优先，未登记回退 settings），管理员可运行时扩容。

        M2M 关系（roles 授权、角色菜单等治理操作）一并纳入快照：挂在返回行的
        ``__m2m__`` 键下（field_name -> 有序 pk 列表），由 _stash_audit_changes 消费。
        """
        from common.core.config import SysConfig

        whitelist = {str(item).strip().lower() for item in (SysConfig.AUDIT_DIFF_MODELS or [])}
        model = getattr(getattr(self, "queryset", None), "model", None)
        model_label = model._meta.label.lower() if model is not None else ""
        if not whitelist or not pk or model is None or model_label not in whitelist:
            return None
        try:
            # 非法主键在这里 filter 会抛 ValidationError/ValueError（500）；diff 无从计算，
            # 交给 get_object 把该路由归一为 404
            model._meta.pk.to_python(pk)
        except (DjangoValidationError, ValueError, TypeError):
            return None
        old_values = self.get_queryset().filter(pk=pk).values().first()
        if old_values is None:
            return None
        m2m_old = self._audit_m2m_snapshot(self.get_queryset().filter(pk=pk).first())
        if m2m_old:
            old_values["__m2m__"] = m2m_old
        return old_values

    def _audit_m2m_snapshot(self, instance: Any) -> Any:
        """M2M 字段快照：{field_name: [str(pk)...]}（无 M2M 字段返回空 dict）。"""
        if instance is None:
            return {}
        snapshot = {}
        for field in instance._meta.many_to_many:
            pks = sorted(str(pk) for pk in getattr(instance, field.name).values_list("pk", flat=True))
            snapshot[field.name] = pks
        return snapshot

    def _stash_audit_changes(self, old_values: Any, *, key_prefix: str = "") -> None:
        """对比更新前后字段值与 M2M 关系，把 diff 挂到当前请求上，由 ApiLoggingMiddleware 写入操作日志。

        ``key_prefix``：批量更新时同一请求涉及多行，字段键加 ``@pk`` 前缀区分行，
        避免后一行覆盖前一行（单行保持原 ``field -> {old,new}`` 形状）。
        """
        m2m_old = old_values.pop("__m2m__", None)
        pk = old_values.get("pk") or old_values.get("id")
        new_values = self.get_queryset().filter(pk=pk).values().first()
        if not new_values:
            return
        changes = {}
        for field, old in old_values.items():
            if field in self.AUDIT_DIFF_IGNORED_FIELDS or field not in new_values:
                continue
            new = new_values[field]
            if old != new:
                changes[field] = {
                    "old": str(old) if old is not None else None,
                    "new": str(new) if new is not None else None,
                }
        if m2m_old:
            # M2M 与标量字段同形态落 changes（old/new 为 pk 逗号串），前端变更历史
            # 无需区分渲染；空清单显示 None（与脱敏空值口径一致）
            m2m_new = self._audit_m2m_snapshot(self.get_queryset().filter(pk=pk).first())
            for field, old_pks in m2m_old.items():
                new_pks = m2m_new.get(field, [])
                if old_pks != new_pks:
                    changes[field] = {
                        "old": ",".join(old_pks) if old_pks else None,
                        "new": ",".join(new_pks) if new_pks else None,
                    }
        if changes and key_prefix:
            changes = {f"{field}@{key_prefix}": value for field, value in changes.items()}
        if changes:
            current_request = get_current_request()
            if current_request is not None:
                # threadlocal 中可能是 DRF Request 包装（IsAuthenticated 会覆盖写入），
                # 统一落到原始 Django request 上，ApiLoggingMiddleware 才能读到；
                # DRF Request.__getattr__ 代理 _request，读侧不受影响
                target = getattr(current_request, "_request", current_request)
                # 同一请求可能有多行 diff（批量更新）：合并而不是覆盖
                existing = getattr(target, "operation_log_changes", None) or {}
                existing.update(changes)
                target.operation_log_changes = existing
                # 输出侧按源模型取脱敏规则（changes 是 JSON 文本，字段级规则无法直接套）
                target.operation_log_model_label = self.queryset.model._meta.label_lower

    def partial_update(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """部分更新{cls}信息"""
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)
