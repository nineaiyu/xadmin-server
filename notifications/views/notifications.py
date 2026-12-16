from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.plumbing import build_array_type, build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.mixins import ListModelMixin

from common.core.modelset import DetailUpdateModelSet
from common.core.response import ApiResponse
from common.swagger.utils import get_default_response_schema
from common.utils import get_logger
from notifications.backends import BACKEND, all_channel_specs
from notifications.models import SystemMsgSubscription, UserMsgSubscription
from notifications.notifications import get_message_cls, system_msgs, user_msgs
from notifications.serializers import (
    SystemMsgSubscriptionByCategorySerializer,
    SystemMsgSubscriptionSerializer,
    UserMsgSubscriptionByCategorySerializer,
    UserMsgSubscriptionSerializer,
)

logger = get_logger(__name__)


class MsgSubscriptionBackend:
    #: 个人订阅页只展示 user_selectable 渠道：站点级渠道（webhook）由管理员统一配置，
    #: 个人勾选等于把自己的通知转发到站点端点（越权外发面）
    only_user_selectable = False

    @extend_schema(
        parameters=None,
        responses=get_default_response_schema(
            {
                "data": build_array_type(
                    build_object_type(
                        properties={
                            "value": build_basic_type(OpenApiTypes.STR),
                            "label": build_basic_type(OpenApiTypes.STR),
                        }
                    )
                )
            }
        ),
    )
    @action(methods=["get"], detail=False)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def backends(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """获取消息通知后端"""
        allowed = None
        if self.only_user_selectable:
            allowed = {spec.code for spec in all_channel_specs() if spec.user_selectable}
        return ApiResponse(
            data=[
                {"value": backend, "label": backend.label}
                for backend in BACKEND  # type: ignore[attr-defined]  # TextChoices 迭代由元类提供
                if backend.is_enable and (allowed is None or str(backend) in allowed)
            ]
        )

    #: 测试消息是否发给「当前登录用户」（个人订阅页=True；系统订阅页发给全部超管=False）
    test_msg_to_request_user = False

    @extend_schema(
        request=build_object_type(
            properties={"message_type": build_basic_type(OpenApiTypes.STR)},
            required=["message_type"],
        ),
        responses=get_default_response_schema(),
    )
    @action(methods=["post"], detail=False)  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
    def test(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """发送测试消息（渠道连通性自检）

        按订阅行的 message_type 找到消息实现类并走真实发送链路：
        系统消息发给全部在用超管，用户消息发给当前用户（个人订阅页）或样例用户。
        """
        message_type = request.data.get("message_type")
        message_cls = get_message_cls(message_type) if message_type else None
        if message_cls is None:
            return ApiResponse(code=1004, detail=_("Unknown message type"))
        try:
            message_cls.send_test_msg(user=request.user if self.test_msg_to_request_user else None)
        except NotImplementedError:
            return ApiResponse(code=1004, detail=_("This message type does not support test sending"))
        except Exception as e:  # noqa: BLE001 渠道异常不暴露内部细节
            logger.exception("send test message failed: %s", e)
            return ApiResponse(code=1001, detail=_("Failed to send test message"))
        return ApiResponse(detail=_("Test message sent"))


class SystemMsgSubscriptionViewSet(ListModelMixin, DetailUpdateModelSet, MsgSubscriptionBackend):
    """系统消息订阅"""

    lookup_field = "message_type"
    # receivers 列序列化每个订阅的 users：不预取会按订阅条数逐行查用户
    queryset = SystemMsgSubscription.objects.prefetch_related("users")
    serializer_class = SystemMsgSubscriptionSerializer
    list_serializer_class = SystemMsgSubscriptionByCategorySerializer

    @extend_schema(responses={200: SystemMsgSubscriptionByCategorySerializer})
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """获取系统消息订阅列表"""
        data = []
        category_children_mapper = {}

        subscriptions = self.get_queryset()
        msg_type_sub_mapper = {}
        for sub in subscriptions:
            msg_type_sub_mapper[sub.message_type] = sub

        for msg in system_msgs:
            message_type = msg["message_type"]
            message_type_label = msg["message_type_label"]
            category = msg["category"]
            category_label = msg["category_label"]

            if category not in category_children_mapper:
                children: list[Any] = []

                data.append({"category": category, "category_label": category_label, "children": children})
                category_children_mapper[category] = children

            sub = msg_type_sub_mapper.get(message_type)
            if sub is None:
                # 新增消息类型尚未进入种子/存量库时自愈补建；并发首访由唯一约束收敛
                sub, created = SystemMsgSubscription.objects.get_or_create(message_type=message_type)
                if created:
                    msg_cls = get_message_cls(message_type)
                    if msg_cls is not None and hasattr(msg_cls, "post_insert_to_db"):
                        try:
                            msg_cls.post_insert_to_db(sub)
                        except Exception:  # noqa: BLE001 单条初始化失败不打断整页
                            logger.warning("init system msg subscription failed: %s", message_type, exc_info=True)
                msg_type_sub_mapper[message_type] = sub
            sub.message_type_label = message_type_label
            category_children_mapper[category].append(sub)

        serializer = self.get_serializer(data, many=True)
        return ApiResponse(data=serializer.data)


class UserMsgSubscriptionViewSet(ListModelMixin, DetailUpdateModelSet, MsgSubscriptionBackend):
    """用户消息订阅"""

    # 个人订阅页的「发送测试」发给自己（系统订阅页则发给全部超管）
    test_msg_to_request_user = True
    # 站点级渠道不在个人页展示（webhook 端点管理员统一配置）
    only_user_selectable = True
    lookup_field = "message_type"
    list_serializer_class = UserMsgSubscriptionByCategorySerializer
    serializer_class = UserMsgSubscriptionSerializer
    # receivers 列序列化每条订阅的 user：不 join 会按订阅条数逐行查用户
    queryset = UserMsgSubscription.objects.select_related("user")

    def get_queryset(self) -> Any:
        return super().get_queryset().filter(user=self.request.user)

    @extend_schema(responses={200: UserMsgSubscriptionByCategorySerializer})
    def list(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """获取用户消息订阅列表"""
        # 数据源 = 用户消息 + 开放自选订阅的系统消息（如主机资源告警）：
        # 系统订阅页的管理员兜底收件不变，个人订阅页是「额外自选」的叠加面
        subscribable_msgs = [
            *user_msgs,
            *(msg for msg in system_msgs if msg.get("user_subscribable")),
        ]
        msg_type_sub_mapper = {sub.message_type: sub for sub in self.get_queryset()}

        # GET 请求补齐缺失订阅（隐含批量写）：并发首访会同时查空、同时逐条
        # create，撞 (user, message_type) 唯一约束而 500。改为一次 bulk_create
        # 并 ignore_conflicts（谁先插入谁生效，后来者静默跳过），随后重查全量
        # 订阅重建映射再组装响应树，保证双方都拿到完整且一致的返回。
        missing_types = [
            msg["message_type"] for msg in subscribable_msgs if msg["message_type"] not in msg_type_sub_mapper
        ]
        if missing_types:
            UserMsgSubscription.objects.bulk_create(
                [
                    UserMsgSubscription(user=request.user, message_type=message_type, receive_backends=[])
                    for message_type in missing_types
                ],
                ignore_conflicts=True,
            )
            msg_type_sub_mapper = {sub.message_type: sub for sub in self.get_queryset()}

        data = []
        category_children_mapper = {}
        for msg in subscribable_msgs:
            message_type = msg["message_type"]
            message_type_label = msg["message_type_label"]
            category = msg["category"]
            category_label = msg["category_label"]

            if category not in category_children_mapper:
                children: list[Any] = []
                data.append({"category": category, "category_label": category_label, "children": children})
                category_children_mapper[category] = children

            sub = msg_type_sub_mapper.get(message_type)
            if not sub:
                # 极端时序兜底（补齐行在重查前被并发删除）：单条补建，同样冲突安全
                sub, _ = UserMsgSubscription.objects.get_or_create(
                    user=request.user, message_type=message_type, defaults={"receive_backends": []}
                )
            sub.message_type_label = message_type_label
            category_children_mapper[category].append(sub)
        serializer = self.get_serializer(data, many=True)
        return ApiResponse(data=serializer.data)
