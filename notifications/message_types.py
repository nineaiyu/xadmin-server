"""系统消息与用户消息实现（自 notifications.py 拆分，行为不变）。

``Message`` 基类与 ``publish_task`` 仍留在 ``notifications.notifications``（celery 任务名
由模块路径派生，不能挪动）；本模块只承载订阅解析与发布两条分支，并复用同一任务对象，
因此 ``publish_task.delay`` 的 patch 点对两者同时生效。
"""

from typing import Any

from common.local import get_current_request
from common.utils import get_logger
from identity.contracts import UserInfo
from notifications.backends import BACKEND, all_backend_codes
from notifications.models import SystemMsgSubscription, UserMsgSubscription
from notifications.notifications import Message, publish_task

logger = get_logger(__name__)


class SystemMessage(Message):
    #: 该系统消息是否允许用户在个人订阅页自选订阅（publish 时并入自选者，
    #: 各自按勾选渠道投递）。默认关闭：仅运维类告警等明确开放的消息置 True。
    user_subscribable = False

    def _subscriber_groups(self, subscription: Any) -> dict[frozenset[str], list[Any]]:
        """收件人按渠道集合分组：系统订阅者用订阅行渠道；自选订阅者（仅
        user_subscribable 消息）用各自勾选渠道；两边都登记的用户渠道取并集。
        站内信不参与分组（get_backend_msg_mapper 内恒发兜底）。
        """
        system_backends = frozenset(BACKEND.filter_enable_backends(subscription.receive_backends))
        # 必须物化为 list：软删除模型的 related manager 返回 SoftDeleteQuerySet，
        # 直接把 QuerySet 传给 celery delay 会因 JSON 序列化失败抛 EncodeError
        system_user_ids = list(subscription.users.values_list("pk", flat=True))
        user_backends_map: dict[Any, frozenset[str]] = {}
        if self.user_subscribable:
            for sub in UserMsgSubscription.objects.filter(message_type=self.get_message_type()):
                backends = frozenset(BACKEND.filter_enable_backends(sub.receive_backends))
                if backends:
                    user_backends_map[sub.user_id] = backends
        groups: dict[frozenset[str], list[Any]] = {}
        system_id_set = set(system_user_ids)
        for user_id in system_user_ids:
            merged = system_backends | user_backends_map.get(user_id, frozenset())
            groups.setdefault(merged, []).append(user_id)
        for user_id, backends in user_backends_map.items():
            if user_id not in system_id_set:
                groups.setdefault(backends, []).append(user_id)
        return groups

    @classmethod
    def get_subscription(cls) -> SystemMsgSubscription:
        """取本消息类型的系统订阅行，缺失时自愈补建（不抛出）。

        运行期缺失的成因是迁移期未跑到 / 种子未复灌；旧实现直接 ``.get()``，
        ``DoesNotExist`` 一路冒泡打断登录、任务回调等业务调用方。补建复用
        ``post_insert_to_db`` 初始化钩子，与 ``post_migrate`` 建出的行语义一致
        （如补齐活跃超管收件人、默认渠道）；钩子自身失败只告警，不影响发布。
        """
        message_type = cls.get_message_type()
        subscription: SystemMsgSubscription | None = SystemMsgSubscription.objects.filter(
            message_type=message_type
        ).first()
        if subscription is None:
            subscription, created = SystemMsgSubscription.objects.get_or_create(message_type=message_type)
            if created:
                try:
                    cls.post_insert_to_db(subscription)
                except Exception:  # noqa: BLE001 初始化钩子失败不阻断发布（订阅行已落库）
                    logger.warning("init system msg subscription failed: %s", message_type, exc_info=True)
                else:
                    logger.info("Create MsgSubscription: type=%s", message_type)
        return subscription

    def publish(self, is_async: bool = False) -> None:
        subscription = self.get_subscription()

        # 按渠道集合分组的收件人（组数 = 渠道组合数，通常 1 组；行为与
        # 「单一收件人集合 + 单一渠道集合」的旧实现等价，除非有自选订阅者）
        groups = self._subscriber_groups(subscription)
        if not any(user_ids for user_ids in groups.values()):
            logger.warning(f"send system msg failed. No receive users found for {self}")
            return
        for receive_backends, receive_user_ids in groups.items():
            if not receive_user_ids:
                continue
            backends_msg_mapper = self.get_backend_msg_mapper(receive_backends)
            if is_async:
                publish_task.delay(receive_user_ids, self._json_safe_backends_msg_mapper(backends_msg_mapper))
            else:
                self.send_msg(receive_user_ids, backends_msg_mapper)

    @classmethod
    def post_insert_to_db(cls, subscription: SystemMsgSubscription) -> None:
        pass

    @classmethod
    def gen_test_msg(cls) -> Any:
        raise NotImplementedError


class UserMessage(Message):
    user: UserInfo

    def __init__(self, user: Any) -> None:
        self.user = user

    def publish(self, is_async: bool = False) -> None:
        """
        发送消息到用户配置的接收方式上
        """
        subscription = UserMsgSubscription.objects.filter(user=self.user, message_type=self.get_message_type()).first()
        if subscription:
            receive_backends = subscription.receive_backends
            receive_backends = BACKEND.filter_enable_backends(receive_backends)
        else:
            receive_backends = []

        backends_msg_mapper = self.get_backend_msg_mapper(receive_backends)
        receive_user_ids = [self.user.id]
        if is_async:
            publish_task.delay(receive_user_ids, self._json_safe_backends_msg_mapper(backends_msg_mapper))
        else:
            self.send_msg(receive_user_ids, backends_msg_mapper)

    @classmethod
    def get_test_user(cls) -> Any:
        """样例收件人：任一用户（测试发送 / 模板默认值展示用）。

        消息模板列表会为每个消息类型各构造一条样例消息，逐次 ``first()`` 会把同一条
        用户查询放大成「消息类型数」条；收件人在一次请求内恒定，按请求复用即可
        （memo 挂在请求对象上，随请求结束回收；无请求上下文时行为不变）。
        """
        request = get_current_request()
        memo = getattr(request, "_notification_test_user", None) if request is not None else None
        if memo is not None:
            return memo
        user = UserInfo.objects.all().first()
        if user is not None and request is not None:
            try:
                request._notification_test_user = user
            except AttributeError:  # 只读请求对象（测试桩）兜底：本次不复用
                pass
        return user

    @classmethod
    def send_test_msg(cls, user: Any = None) -> None:
        """用户消息的测试发送：收件人默认样例用户（`get_test_user`），渠道取已启用后端。

        覆盖基类「发给全部超管」的语义——用户消息（如异地登录提醒）发给超管没有意义，
        发给一个真实用户才能验证模板与渠道是否可用；`user` 非空时按指定用户发送。

        无样例的消息类型同样抛 NotImplementedError（与基类同口径，避免静默无效）。
        """
        msg = cls.gen_test_msg()
        if not msg:
            raise NotImplementedError(f"no test message sample for {cls.get_message_type()}")
        target = user or cls.get_test_user()
        if target is None:
            logger.warning("send test msg failed. No user found for %s", cls.get_message_type())
            return
        backends_msg_mapper = msg.get_backend_msg_mapper(all_backend_codes())
        if not backends_msg_mapper:
            logger.warning("send test msg skipped. No enabled backend for %s", cls.get_message_type())
            return
        msg.send_msg([target.pk], backends_msg_mapper)

    @classmethod
    def gen_test_msg(cls) -> Any:
        raise NotImplementedError
