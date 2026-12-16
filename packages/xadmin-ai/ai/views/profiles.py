#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 配置档案视图：多套凭据 + 采样/行为参数，至多一个激活。"""

from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.viewsets import GenericViewSet

from ai.models.ai import AiProfile
from ai.serializers.ai import AiProfileSerializer
from ai.services.assistant.ai import set_active_profile
from ai.views.payload import request_payload
from common.core.filter import BaseFilterSet
from common.core.modelset import (
    BaseViewSet,
    CreateAction,
    DestroyAction,
    DetailAction,
    ListAction,
    SearchColumnsAction,
    SearchFieldsAction,
    UpdateAction,
)
from common.core.response import ApiResponse
from common.core.throttle import AiThrottleMixin
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger, parse_bool

logger = get_logger(__name__)

#: 连通性任务归属：task_id 在 celery 结果后端是全局命名空间，回读时必须校验
#: 「任务由当前用户针对当前档案提交」，否则任意登录用户猜到/拿到 task_id 即可
#: 读取他人档案的探测结论。TTL 覆盖前端轮询窗口（60s）即可，结果本身另有保留期。
AI_PROFILE_TEST_TASK_KEY_PREFIX = "ai_profile_test_task_"
AI_PROFILE_TEST_TASK_TTL = 3600


def _remember_test_task(task_id: Any, profile: Any, user: Any) -> None:
    """登记 task_id → (profile, user) 归属；缓存故障不阻断提交（回读会 fail-closed）。"""
    try:
        cache.set(
            f"{AI_PROFILE_TEST_TASK_KEY_PREFIX}{task_id}",
            {"profile": str(profile.pk), "user": getattr(user, "pk", None)},
            AI_PROFILE_TEST_TASK_TTL,
        )
    except Exception:  # noqa: BLE001 缓存不可用不应让探测提交失败
        logger.warning("ai profile test task ownership cache failed", exc_info=True)


def _test_task_owned_by(task_id: str, profile: Any, user: Any) -> bool:
    """回读归属校验：未登记、档案不匹配、提交者不匹配一律视为不存在。"""
    try:
        owner = cache.get(f"{AI_PROFILE_TEST_TASK_KEY_PREFIX}{task_id}")
    except Exception:  # noqa: BLE001 缓存故障 fail-closed
        return False
    if not isinstance(owner, dict):
        return False
    return owner.get("profile") == str(profile.pk) and str(owner.get("user")) == str(getattr(user, "pk", None))


class AiProfileFilter(BaseFilterSet):
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")
    model = filters.CharFilter(field_name="model", lookup_expr="icontains")

    class Meta:
        model = AiProfile
        fields = ["name", "model", "is_active", "creator", "created_time"]


class AiProfileViewSet(
    AiThrottleMixin,
    BaseViewSet,
    CreateAction,
    DestroyAction,
    UpdateAction,
    ListAction,
    DetailAction,
    SearchFieldsAction,
    SearchColumnsAction,
    GenericViewSet,
):
    """AI 配置档案

    多套凭据 + 采样/行为参数，至多一个激活。

    - 激活（activate）后供对应用途的 AI 链路使用；删除激活行 / 停用（deactivate）
      后回落 Setting 体系历史配置（category=ai）；
    - 用途（purpose）分流：chat 供问答/聊天、structured 供 NL 查数/动作草稿；
      每种用途至多一个激活档案，未配 structured 时结构化链路回落 chat 档案；
    - api_key 明文只进不出（加密落库，回显 api_key_set 布尔）；
    - test：按档案当前持久化值真实 ping 一次 LLM；
    - probe：按序探测 JSON / tool_calls / reasoning（可选 vision）四项能力并落 capabilities。
    """

    queryset = AiProfile.objects.all()
    serializer_class = AiProfileSerializer
    filterset_class = AiProfileFilter
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    ordering = ["-is_active", "name"]
    ordering_fields = ["name", "is_active", "updated_time", "created_time"]
    select_related_fields = ("creator",)

    #: test / probe 均外呼供应商（probe 多次调用）：按管理类重操作限流
    ai_admin_actions = ("test", "probe")

    def perform_create(self, serializer: Any) -> None:
        # 先清同用途激活行再插入：用途级部分唯一索引（uniq_ai_profile_purpose_active）下
        # 「带 is_active=true 直接新建」才不会在插入瞬间撞约束；锁同用途行串行化并发激活
        from django.db import IntegrityError, transaction

        purpose = serializer.validated_data.get("purpose") or AiProfile.Purpose.CHAT

        def _create() -> Any:
            with transaction.atomic():
                if serializer.validated_data.get("is_active"):
                    list(
                        AiProfile.objects.select_for_update()
                        .filter(purpose=purpose)
                        .order_by("pk")
                        .values_list("pk", flat=True)
                    )
                    AiProfile.objects.filter(is_active=True, purpose=purpose).update(is_active=False)
                return serializer.save()

        try:
            instance = _create()
        except IntegrityError:
            instance = _create()
        if instance.is_active:
            set_active_profile(instance, True)

    def perform_update(self, serializer: Any) -> None:
        from django.db import IntegrityError, transaction

        purpose = serializer.validated_data.get("purpose") or serializer.instance.purpose

        def _update() -> Any:
            with transaction.atomic():
                if serializer.validated_data.get("is_active"):
                    list(
                        AiProfile.objects.select_for_update()
                        .filter(purpose=purpose)
                        .order_by("pk")
                        .values_list("pk", flat=True)
                    )
                    AiProfile.objects.exclude(pk=serializer.instance.pk).filter(is_active=True, purpose=purpose).update(
                        is_active=False
                    )
                return serializer.save()

        try:
            instance = _update()
        except IntegrityError:
            instance = _update()
        if instance.is_active:
            set_active_profile(instance, True)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="activate")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def activate(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """激活档案

        同一 purpose 内至多一个激活档案（chat / structured / embedding 各自独立）；
        全局激活数可大于一，按用途分别清理。
        """
        set_active_profile(self.get_object(), True)
        return ApiResponse(detail=_("Profile activated"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="deactivate")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def deactivate(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """停用档案

        AI 全链路回落 Setting 体系历史配置
        """
        set_active_profile(self.get_object(), False)
        return ApiResponse(detail=_("Profile deactivated"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="test")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def test(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """档案连通性探测

        api_key 用已存密钥；外呼下沉 celery，返回 task_id 供 test-result 回读
        """
        from ai.tasks import test_ai_profile_task

        profile = self.get_object()
        if not profile.is_configured:
            return ApiResponse(code=1001, detail=_("Fill in base URL, API key and model before testing"))
        task = test_ai_profile_task.delay(str(profile.pk))
        _remember_test_task(task.id, profile, request.user)
        payload: dict[str, Any] = {"task_id": task.id, "state": task.state}
        # eager（测试 / E2E / CELERY_TASK_ALWAYS_EAGER）下任务已就地跑完：结果直接带回，
        # 前端不必再轮询（这类环境没有结果后端，AsyncResult 永远读不到结论）
        if task.state == "SUCCESS" and isinstance(getattr(task, "result", None), dict):
            outcome = task.result
            payload.update({"ok": bool(outcome.get("ok")), "detail": str(outcome.get("detail") or "")})
        return ApiResponse(data=payload, detail=_("Connectivity test submitted"))

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["get"], detail=True, url_path="test-result")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def test_result(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """连通性探测结果

        按 task_id 回读异步探测结论：PENDING/STARTED 表示仍在执行
        """
        from celery.result import AsyncResult

        profile = self.get_object()  # 走权限与数据域校验
        task_id = str(request.query_params.get("task_id") or "").strip()
        if not task_id:
            return ApiResponse(code=1001, detail=_("Missing task id"))
        if not _test_task_owned_by(task_id, profile, request.user):
            # 不区分「不存在」与「不属于你」：避免把 task_id 当成存在性探针
            return ApiResponse(code=1001, detail=_("Task result not found"))
        if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False) and not getattr(
            settings, "CELERY_TASK_STORE_EAGER_RESULT", False
        ):
            # eager 且未开启结果持久化时结果后端永远读不到结论：直接按 PENDING 返回，
            # 避免访问 AsyncResult 触发 celery「结果未存储」的 RuntimeWarning
            return ApiResponse(data={"task_id": task_id, "state": "PENDING"})
        result = AsyncResult(task_id)
        state = result.state
        data: dict[str, Any] = {"task_id": task_id, "state": state}
        if state == "SUCCESS":
            payload = result.result if isinstance(result.result, dict) else {}
            data.update({"ok": bool(payload.get("ok")), "detail": str(payload.get("detail") or "")})
            # probe 任务的结果载荷（能力探测 dict）随轮询带回，test 任务无该键
            if isinstance(payload.get("result"), dict):
                data["result"] = payload["result"]
        elif state == "FAILURE":
            data.update({"ok": False, "detail": str(result.result)[:255]})
        return ApiResponse(data=data)

    @extend_schema(responses=get_default_response_schema())
    @action(methods=["post"], detail=True, url_path="probe")  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def probe(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """能力探测

        按序验证 JSON / tool_calls / reasoning（可选 vision）并落 capabilities

        - 请求体可选 ``capabilities``（能力子集）与 ``vision``（是否追加多模态探测）；
        - 探测不阻断：单项失败只记录 ok=False + 可读原因，返回结果供前端提示与人工修正；
        - 结果写回档案（capabilities + probed_at），可 PATCH 手工覆盖。
        """
        from ai.services.assistant.ai_probe import ALL_CAPABILITIES
        from ai.tasks import probe_ai_profile_task

        profile = self.get_object()
        if not profile.is_configured:
            return ApiResponse(code=1001, detail=_("Fill in base URL, API key and model before testing"))
        payload = request_payload(request)
        requested = payload.get("capabilities")
        requested = [str(item) for item in requested] if isinstance(requested, list) else None
        if requested:
            unknown = [name for name in requested if name not in ALL_CAPABILITIES]
            if unknown:
                return ApiResponse(code=1001, detail=_("Unknown capability: {}").format(", ".join(unknown[:5])))
        try:
            vision = parse_bool(payload.get("vision", False))
        except ValueError:
            return ApiResponse(code=1004, detail=_("Invalid boolean value"))
        # 探测多次外呼供应商（最长 4 × timeout），下沉 Celery；请求只排队并返回 task_id
        task = probe_ai_profile_task.delay(str(profile.pk), requested, vision)
        _remember_test_task(task.id, profile, request.user)
        if task.state == "SUCCESS" and isinstance(getattr(task, "result", None), dict):
            outcome = task.result
            if outcome.get("ok"):
                return ApiResponse(data=outcome.get("result") or {}, detail=_("Model probe finished"))
            return ApiResponse(code=1002, detail=str(outcome.get("detail") or ""))
        return ApiResponse(
            data={"task_id": task.id, "state": task.state},
            detail=_("Model probe submitted"),
        )
