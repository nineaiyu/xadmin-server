"""通知消息基类与异步发布任务（注册表、消息子类拆至同包其它模块）。

门面：``SystemMessage`` / ``UserMessage`` 实现在 ``notifications.message_types``、注册表与
后端渲染注册在 ``notifications.message_registry``、``register_message`` /
``get_message_cls`` 在 ``notifications.registry``，均在此再导出，导入面保持不变。

``publish_task`` 与 ``Message`` 必须留在本模块：celery 任务名由模块路径派生
（``notifications.notifications.publish_task``），且 ``retry_or_log`` / ``get_users_by_pks``
的 patch 点就在本模块。
"""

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
from identity.contracts import get_superusers, get_users_by_pks
from notifications.backends import BACKEND, SPEC_BY_CODE, all_backend_codes, resolve_backend
from notifications.backends.specs import channel_spec_by_code
from notifications.message_registry import (
    BACKEND_MSG_RENDERERS,
    html_message_backends,
)
from notifications.message_registry import (
    SYSTEM_MESSAGE_REGISTRY as SYSTEM_MESSAGE_REGISTRY,
)
from notifications.message_registry import (
    USER_MESSAGE_REGISTRY as USER_MESSAGE_REGISTRY,
)
from notifications.message_registry import (
    register_backend_msg as register_backend_msg,
)
from notifications.message_registry import (
    system_msgs as system_msgs,
)
from notifications.message_registry import (
    user_msgs as user_msgs,
)

logger = get_logger(__name__)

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
            resolved = resolve_backend(backend)
            if resolved is None:
                # 订阅数据里可能残留已下线渠道（如 dingtalk），跳过而不是打断发布链路
                logger.warning("Unknown notification backend %r, skip it", backend)
                continue
            backend = resolved
            if not backend.is_enable:
                continue
            spec = channel_spec_by_code(str(backend))
            is_dynamic = spec is not None and spec.code not in SPEC_BY_CODE
            method_name = BACKEND_MSG_RENDERERS.get(backend)
            if method_name is None:
                method_name = spec.renderer if spec is not None and is_dynamic else "get_common_msg"
            get_msg_method = getattr(self, method_name, None)
            if get_msg_method is None:
                logger.warning(
                    "Notification backend %s declares missing renderer %r, fallback to common message",
                    backend,
                    method_name,
                )
                get_msg_method = self.get_common_msg
            # 模板覆盖收口：渠道渲染完成后统一套用 DB 覆盖（未配置零行为变化）
            msg = self.apply_template_override(get_msg_method())
            if str(backend) in html_message_backends():
                # HTML 渠道正文统一白名单净化（按渠道分派，覆盖默认模板与 DB 覆盖渲染
                # 两条路径，测试消息同口径）。净化幂等：公告路径已在 serializer 净化过，
                # 此处二次净化结果一致，无行为漂移。
                msg = {**msg, "message": sanitize_rich_text(msg.get("message"))}
            if is_dynamic:
                # 插件 / 运行期自定义渠道：消息类型随载荷带到投递侧（celery JSON 往返不丢），供 provider 的 notice 使用
                msg = {**msg, "message_type": self.get_message_type()}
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
                resolved = resolve_backend(backend)
                if resolved is None:
                    logger.warning("Unknown notification backend %r, skip it", backend)
                    continue
                client = resolved.client()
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
        backends_msg_mapper = msg.get_backend_msg_mapper(all_backend_codes())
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


# 消息子类与消息类注册函数拆至独立模块：经模块级 __getattr__ 延迟再导出（保持调用面，
# 避免 registry / message_types 反向导入本模块成环）。
_LAZY_EXPORTS = {
    "SystemMessage": "notifications.message_types",
    "UserMessage": "notifications.message_types",
    "get_message_cls": "notifications.registry",
    "register_message": "notifications.registry",
}

if TYPE_CHECKING:
    # 静态类型面显式再导出（运行期走 __getattr__ 惰性加载，避免反向导入成环）
    from notifications.message_types import SystemMessage as SystemMessage  # noqa: F401
    from notifications.message_types import UserMessage as UserMessage  # noqa: F401
    from notifications.registry import get_message_cls as get_message_cls  # noqa: F401
    from notifications.registry import register_message as register_message  # noqa: F401


def __getattr__(name: str) -> Any:
    module = _LAZY_EXPORTS.get(name)
    if module is not None:
        from importlib import import_module

        return getattr(import_module(module), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
