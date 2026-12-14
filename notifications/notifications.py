import json
import textwrap
from functools import cached_property
from typing import TYPE_CHECKING, Any

from celery import shared_task
from django.db import OperationalError as DatabaseOperationalError
from django.utils.translation import gettext_lazy as _
from html2text import HTML2Text
from kombu.exceptions import OperationalError as BrokerOperationalError

from common.celery.retry import retry_or_log
from common.utils import get_logger
from common.utils.display import user_label
from common.utils.sanitize import sanitize_rich_text
from identity.services import UserInfo, get_superusers, get_users_by_pks
from notifications.backends import BACKEND, all_channel_specs
from notifications.models import SystemMsgSubscription, UserMsgSubscription

logger = get_logger(__name__)

# 消息类型显式注册表（替代元类隐式收集）。
# 消息子类用 @register_message 装饰后进入对应注册表；
# 结构与历史版本一致：{message_type, message_type_label, category, category_label}
SYSTEM_MESSAGE_REGISTRY: list[dict[str, Any]] = []
USER_MESSAGE_REGISTRY: list[dict[str, Any]] = []
# 兼容别名：既有消费方（notifications/views/notifications.py）沿用旧名
system_msgs = SYSTEM_MESSAGE_REGISTRY
user_msgs = USER_MESSAGE_REGISTRY

# 后端消息渲染方法注册表（新增后端不再修改 Message 基类）。
# key: BACKEND 成员；value: Message 实例上的渲染方法名；未注册的后端回退 get_common_msg
BACKEND_MSG_RENDERERS: dict[Any, str] = {}


# 正文按 HTML 渲染的渠道（站内信前端 v-html 展示、邮件 html_message 投递）：
# 渲染收口处对正文做白名单净化。存量缺口：公告路径在 serializer 入库前已净化，
# 但通知链路（含 DB 模板覆盖渲染）从未净化——模板文本与变量值（如审批标题等
# 用户可控数据）都可能携带 <script>/on* 注入 payload，落库 MessageContent 后即成
# 存储型 XSS。SMS/IM 渠道正文是纯文本（get_text_msg 已用 html2text 剥离标签），
# 不做 HTML 净化（净化反而会把纯文本当片段转义）。
def html_message_backends() -> frozenset[str]:
    """支持 HTML 正文的渠道集合（内置 + 运行期登记，随注册动态更新）。"""
    return frozenset(BACKEND(spec.code) for spec in all_channel_specs() if spec.html)


def register_backend_msg(backend: Any, method_name: str) -> str:
    """注册后端消息渲染方法（方法可挂在 Message 或任意消息子类上）。"""
    BACKEND_MSG_RENDERERS[BACKEND(backend)] = method_name
    return method_name


# 异步发布的可重试故障：数据库连接抖动 / 网络超时 / broker 暂时不可用。
# 参数错误、模板渲染异常不在其中——重试它们只会把一次失败拖成数倍耗时。
TRANSIENT_PUBLISH_ERRORS = (DatabaseOperationalError, BrokerOperationalError, TimeoutError, ConnectionError)


@shared_task(bind=True, verbose_name=_("Publish the station message"))  # type: ignore[untyped-decorator]  # 第三方装饰器（celery / django / DRF）无类型存根：函数自身标注完整，此处不因装饰器降级
def publish_task(self: Any, receive_user_ids: Any, backends_msg_mapper: dict[Any, Any]) -> None:
    """异步分发一条已渲染的通知（瞬时故障有界退避重试）。

    旧实现失败即抛出、消息永久丢失。重试只覆盖 ``TRANSIENT_PUBLISH_ERRORS``，
    并复用统一退避范式（上限 3 次后记错误日志结束）。
    重试幂等：``send_msg`` 逐渠道 try/except，瞬时异常只可能从渠道循环之前的
    收件人加载阶段抛出——该阶段没有任何写入，重试不会产生重复站内信；渠道内部
    写入的异常各自隔离并记日志，不进重试（重复投递的代价高于单条丢弃）。
    """
    try:
        Message.send_msg(receive_user_ids, backends_msg_mapper)
    except TRANSIENT_PUBLISH_ERRORS as exc:
        retry_or_log(
            self,
            exc,
            what=f"publish notification to {len(receive_user_ids or [])} recipient(s)",
            base_seconds=30,
            max_retries=3,
        )


class Message:
    """
    这里封装了什么？
        封装不同消息的模板，提供统一的发送消息的接口
        - publish 该方法的实现与消息订阅的表结构有关
        - send_msg
    """

    message_type_label: str
    category: str
    category_label: str
    text_msg_ignore_links = True

    @classmethod
    def get_message_type(cls) -> str:
        return cls.__name__

    def publish_async(self) -> None:
        self.publish(is_async=True)

    @classmethod
    def gen_test_msg(cls) -> Any:
        raise NotImplementedError

    def publish(self, is_async: bool = False) -> None:
        raise NotImplementedError

    def get_backend_msg_mapper(self, backends: Any) -> dict[Any, Any]:
        backends = set(backends)
        backends.add(BACKEND.SITE_MSG)  # 站内信必须发
        backends_msg_mapper = {}
        for backend in backends:
            try:
                backend = BACKEND(backend)
            except ValueError:
                # 订阅数据里可能残留已下线渠道（如 dingtalk），跳过而不是打断发布链路
                logger.warning("Unknown notification backend %r, skip it", backend)
                continue
            if not backend.is_enable:
                continue
            method_name = BACKEND_MSG_RENDERERS.get(backend, "get_common_msg")
            get_msg_method = getattr(self, method_name)
            # 模板覆盖收口：渠道渲染完成后统一套用 DB 覆盖（未配置零行为变化）
            msg = self.apply_template_override(get_msg_method())
            if backend in html_message_backends():
                # HTML 渠道正文统一白名单净化（按渠道分派，覆盖默认模板与 DB 覆盖渲染
                # 两条路径，测试消息同口径）。净化幂等：公告路径已在 serializer 净化过，
                # 此处二次净化结果一致，无行为漂移。
                msg = {**msg, "message": sanitize_rich_text(msg.get("message"))}
            backends_msg_mapper[backend] = msg
        return backends_msg_mapper

    @classmethod
    def template_variables(cls) -> tuple[str, ...]:
        """该消息类型可用的自定义模板变量名（子类按需覆写，供管理页提示与校验）。"""
        return ()

    def get_template_vars(self) -> dict[str, Any]:
        """模板渲染可用的业务变量值（默认空，子类按需覆写）。"""
        return {}

    @property
    def user_display(self) -> str:
        """接收人展示名（昵称优先，空则用户名；取值单源 common.utils.display.user_label）。

        样例消息（模板预览、守护测试）可能没有真实用户，系统级消息也可能没有
        接收人——此处退化为占位符，避免渲染期抛错导致整条通知静默丢失。
        """
        user = getattr(self, "user", None)
        if user is None:
            return "-"
        return user_label(user)

    @property
    def user_username(self) -> str:
        """接收人用户名（同上：无用户时退化为占位符）。"""
        user = getattr(self, "user", None)
        return user.username if user is not None else "-"

    def apply_template_override(self, msg: dict[str, Any]) -> dict[str, Any]:
        """套用 DB 模板覆盖（未配置或渲染异常时原样返回）。"""
        from notifications.template_registry import apply_override

        return apply_override(self.get_message_type(), msg, extra=self.get_template_vars())

    @staticmethod
    def _json_safe_backends_msg_mapper(backends_msg_mapper: Any) -> dict[Any, Any]:
        """消息 payload 的 JSON 序列化兜底（celery 异步通道）。

        与「QuerySet 必须物化」同源的序列化边界问题：subject 常来自
        gettext_lazy 的字典取值（EVENT_TITLES 等），是 lazy 代理对象，
        直接进 celery delay 会抛 EncodeError，通知静默丢失（调用方 catch）。
        统一在此物化为纯 JSON 类型。
        """
        payload: dict[Any, Any] = json.loads(json.dumps(backends_msg_mapper, default=str))
        return payload

    @staticmethod
    def send_msg(receive_user_ids: Any, backends_msg_mapper: dict[Any, Any]) -> None:
        # 收件人只查一次：渠道数可达 7，逐渠道重复 same query 无收益
        users = list(get_users_by_pks(receive_user_ids))
        for backend, msg in backends_msg_mapper.items():
            try:
                backend = BACKEND(backend)
                client = backend.client()
                client.send_msg(users, **msg)
            except NotImplementedError:
                continue
            except Exception:  # noqa: BLE001 单渠道失败不影响其他渠道
                # 只记录后端名与接收人数，不记录正文/凭据
                logger.exception(
                    "notification send failed. backend=%s recipients=%s",
                    backend,
                    len(receive_user_ids or []),
                )

    @classmethod
    def send_test_msg(cls, user: Any = None) -> None:
        """发送测试消息（渠道连通性自检）：收件人默认全部超管，渠道取当前已启用后端。

        历史缺陷：此前传 `backends = []`（list）给 `send_msg`（期望 dict），
        迭代 `.items()` 直接抛 AttributeError，测试消息**从未真正送达**。
        现改为走与正式发布同一套渠道渲染（`get_backend_msg_mapper`，站内信恒可用，
        邮件/短信按各自开关过滤），保证测试消息能真实落库/投递。

        `user` 非空时只发给该用户（个人消息订阅页「发送测试」= 发给自己）。

        无上下文样例的消息类型（`gen_test_msg` 返回空，如重置密码成功提醒需要真实请求）：
        **抛 NotImplementedError** 由调用方归一为「该消息类型不支持测试发送」——
        旧行为是静默 return，管理员点「发送测试消息」后看不到任何反馈（静默无效）。
        """
        msg = cls.gen_test_msg()
        if not msg:
            raise NotImplementedError(f"no test message sample for {cls.get_message_type()}")
        if user is not None:
            user_ids = [user.pk]
        else:
            user_ids = list(get_superusers().values_list("pk", flat=True))
        if not user_ids:
            logger.warning("send test msg failed. No recipient found for %s", cls.get_message_type())
            return
        backends_msg_mapper = msg.get_backend_msg_mapper(list(BACKEND))
        if not backends_msg_mapper:
            logger.warning("send test msg skipped. No enabled backend for %s", cls.get_message_type())
            return
        msg.send_msg(user_ids, backends_msg_mapper)

    @staticmethod
    def get_common_msg() -> dict[str, Any]:
        return {"subject": "", "message": ""}

    def get_html_msg(self) -> dict[str, Any]:
        return self.get_common_msg()

    def get_text_msg(self) -> dict[str, Any]:
        h = HTML2Text()
        h.body_width = 90
        msg = self.get_html_msg()
        content = msg["message"]
        h.ignore_links = self.text_msg_ignore_links
        msg["message"] = h.handle(content)
        return msg

    @cached_property
    def common_msg(self) -> dict[str, Any]:
        return self.get_common_msg()

    @cached_property
    def text_msg(self) -> dict[str, Any]:
        msg = self.get_text_msg()
        return msg

    @cached_property
    def html_msg(self) -> dict[str, Any]:
        msg = self.get_html_msg()
        return msg

    @cached_property
    def html_msg_with_sign(self) -> dict[str, Any]:
        msg = self.get_html_msg()
        msg["message"] = textwrap.dedent("""
        {}
        <small>
        <br />
        —
        <br />
        {}
        </small>
        """).format(msg["message"], self.signature)
        return msg

    @cached_property
    def text_msg_with_sign(self) -> dict[str, Any]:
        msg = self.get_text_msg()
        msg["message"] = textwrap.dedent("""
        {}
        —
        {}
        """).format(msg["message"], self.signature)
        return msg

    @cached_property
    def signature(self) -> str:
        return "Xadmin Server"

    # --------------------------------------------------------------
    # 支持不同发送消息的方式定义自己的消息内容，比如有些支持 html 标签
    def get_email_msg(self) -> dict[str, Any]:
        return self.html_msg_with_sign

    def get_site_msg_msg(self) -> dict[str, Any]:
        return self.html_msg

    def get_sms_msg(self) -> dict[str, Any]:
        return self.text_msg_with_sign

    @classmethod
    def get_all_sub_messages(cls) -> list[Any]:
        def get_subclasses(cls: Any) -> Any:
            """returns all subclasses of argument, cls"""
            if issubclass(cls, type):
                subclasses = cls.__subclasses__(cls)
            else:
                subclasses = cls.__subclasses__()
            for subclass in subclasses:
                subclasses.extend(get_subclasses(subclass))
            return subclasses

        messages_cls: list[Any] = get_subclasses(cls)
        return messages_cls

    @classmethod
    def test_all_messages(cls, ding: bool = True, wecom: bool = False) -> None:
        """逐个消息类型发测试消息（对接方自检用）。

        `ding`/`wecom` 为历史钉钉/企微渠道参数：渠道已下线（现仅站内信/邮件/短信），
        `gen_test_msg` 均无参数签名，保留形参仅为兼容旧调用，不再向下传递。
        """
        for _cls in cls.get_all_sub_messages():
            try:
                _cls.send_test_msg()
            except NotImplementedError:
                continue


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
        return UserInfo.objects.all().first()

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
        backends_msg_mapper = msg.get_backend_msg_mapper(list(BACKEND))
        if not backends_msg_mapper:
            logger.warning("send test msg skipped. No enabled backend for %s", cls.get_message_type())
            return
        msg.send_msg([target.pk], backends_msg_mapper)

    @classmethod
    def gen_test_msg(cls) -> Any:
        raise NotImplementedError


# 实现拆至 notifications.registry：经模块级 __getattr__ 延迟再导出（保持调用面，避免循环导入）。
_MOVED_EXPORTS = ("get_message_cls", "register_message")

if TYPE_CHECKING:
    # 静态类型面显式再导出（运行期仍走 __getattr__ 惰性加载，避免 registry 反向导入成环）
    from notifications.registry import get_message_cls as get_message_cls  # noqa: F401
    from notifications.registry import register_message as register_message  # noqa: F401


def __getattr__(name: str) -> Any:
    if name in _MOVED_EXPORTS:
        from importlib import import_module

        return getattr(import_module("notifications.registry"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
