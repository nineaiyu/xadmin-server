import importlib
import inspect
from typing import Any

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from common.utils import get_logger
from notifications.backends.specs import (
    CHANNEL_SPECS as CHANNEL_SPECS,
)
from notifications.backends.specs import (
    SPEC_BY_CODE as SPEC_BY_CODE,
)
from notifications.backends.specs import (
    ChannelSpec as ChannelSpec,
)
from notifications.backends.specs import (
    all_channel_specs as all_channel_specs,  # noqa: F401 消费侧统一入口（内置 + 运行期登记 + 插件）
)
from notifications.backends.specs import (
    channel_provider as channel_provider,
)
from notifications.backends.specs import (
    channel_spec_by_code as channel_spec_by_code,
)
from notifications.backends.specs import (
    plugin_channel_contribution as plugin_channel_contribution,
)

logger = get_logger(__name__)

client_name_mapper: dict[str, str] = {}


class _DisabledBackendClient:
    """渠道模块加载失败时的占位客户端：永远禁用，避免订阅/发布链路 KeyError。"""

    @staticmethod
    def is_enable() -> bool:
        return False

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"notification backend is unavailable: {name}")


_DISABLED_CLIENT = _DisabledBackendClient()


class PluginBackend(str):
    """动态通知渠道的后端标识（``str`` 子类，可作 dict key / JSON key，与内置成员按值兼容）。

    不扩 ``BACKEND`` 枚举（序列化契约）：值即渠道 code，行为面与 ``BACKEND`` 成员对齐
    （``label`` / ``is_enable`` / ``client()`` / ``get_account``），由扩展点贡献或运行期
    ``register_channel_spec`` 登记的 spec 实时解析。
    """

    _spec: ChannelSpec

    def __new__(cls, code: str, spec: ChannelSpec) -> "PluginBackend":
        instance = super().__new__(cls, code)
        instance._spec = spec
        return instance

    @property
    def code(self) -> str:
        return str(self)

    @property
    def plugin(self) -> bool:
        """是否由插件扩展点贡献（运行期 ``register_channel`` 登记的自定义渠道为 False）。"""
        return self._spec.plugin

    @property
    def label(self) -> Any:
        return self._spec.label or str(self)

    @property
    def is_enable(self) -> bool:
        setting = self._spec.enable_setting
        if not setting:
            return True
        return bool(getattr(settings, setting, False))

    def client(self) -> Any:
        return _PluginChannelClient(self)

    def get_account(self, user: Any) -> Any:
        field = self._spec.account_field
        return getattr(user, field, None) if field else None


def _provider_accepts_context(provider: Any) -> bool:
    """provider 是否接受 ``context`` 关键字（与扩展点 hub 同口径，兼容单参 provider）。"""
    try:
        params = inspect.signature(provider).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(param.name == "context" or param.kind is inspect.Parameter.VAR_KEYWORD for param in params)


class _PluginChannelClient:
    """插件 / 运行期自定义渠道客户端：按渠道 code 解析投递 provider。

    解析顺序：扩展点 ``core.notification.channel`` 贡献优先（插件卸载后即时失效），
    否则取运行期 ``register_channel(..., provider=...)`` 登记的 provider；两者皆无时告警
    跳过并返回 None（不阻断其它渠道投递）。provider 异常不在此吞掉，由投递链路按单渠道
    隔离并记日志（见 ``Message.send_msg`` / 报表 ``_deliver_im``）。
    """

    def __init__(self, backend: PluginBackend) -> None:
        self.backend = backend
        self.code = backend.code
        self.spec = backend._spec

    def get_account(self, user: Any) -> Any:
        return self.backend.get_account(user)

    def send_msg(self, users: Any, message: Any = "", subject: Any = "", **msg: Any) -> Any:
        # message_type 由渲染阶段随消息载荷携带（跨 celery JSON 序列化保留），不进 provider 的 msg
        message_type = msg.pop("message_type", "")
        notice = {
            "users": list(users),
            "message_type": message_type,
            "msg": {"subject": subject, "message": message, **msg},
            "code": self.code,
        }
        contribution = plugin_channel_contribution(self.code)
        if contribution is not None:
            from common.core.plugin.hub import get_extension_hub
            from common.core.plugin.standard_points import NOTIFICATION_CHANNEL_POINT

            context = {
                "code": self.code,
                "message_type": message_type,
                "contribution_id": contribution.contribution_id,
            }
            return get_extension_hub().call_contribution(
                NOTIFICATION_CHANNEL_POINT,
                contribution.contribution_id,
                notice,
                context=context,
            )
        provider = channel_provider(self.code)
        if provider is None:
            if self.spec.plugin:
                logger.warning("Plugin notification channel %s is no longer registered, skip it", self.code)
            else:
                logger.warning(
                    "Runtime notification channel %s has no delivery provider registered, skip it",
                    self.code,
                )
            return None
        context = {
            "code": self.code,
            "message_type": message_type,
            "contribution_id": "runtime",
        }
        if _provider_accepts_context(provider):
            return provider(notice, context=context)
        return provider(notice)


def resolve_backend(code: Any) -> Any | None:
    """动态解析渠道标识：内置返回 ``BACKEND`` 成员，插件 / 运行期自定义渠道返回 ``PluginBackend``，未知返回 None。

    每次调用实时读取当前渠道规格与扩展点贡献，保证贡献注册 / 卸载与运行期登记即时生效。
    """
    if code is None:
        return None
    if isinstance(code, PluginBackend):
        code = str(code)
    try:
        return BACKEND(code)
    except (TypeError, ValueError):
        pass
    spec = channel_spec_by_code(str(code))
    if spec is not None and spec.code not in SPEC_BY_CODE:
        return PluginBackend(spec.code, spec)
    return None


def all_backend_codes() -> list[Any]:
    """全部渠道标识（内置枚举成员在前、运行期自定义 / 插件渠道按规格顺序追加）。"""
    codes: list[Any] = list(BACKEND)
    seen = {str(item) for item in codes}
    for spec in all_channel_specs():
        if spec.code in seen:
            continue
        seen.add(spec.code)
        codes.append(PluginBackend(spec.code, spec))
    return codes


class BACKEND(models.TextChoices):
    EMAIL = "email", _("Email")
    SITE_MSG = "site_msg", _("Site message")
    SMS = "sms", _("SMS")
    # 企业 IM 渠道：收件账号来自对应 flavor 的 OAuth 绑定（见 backends/im_base.py）
    DINGTALK = "dingtalk", _("DingTalk")
    WECOM = "wecom", _("WeCom")
    FEISHU = "feishu", _("FeiShu")
    # 站点级转发渠道：消息与目标用户整体 POST 到管理员配置的端点（见 backends/webhook.py）
    WEBHOOK = "webhook", _("Webhook")

    @property
    def client(self) -> Any:
        # 加载失败的渠道返回禁用占位，而不是把 KeyError 抛到通知发布/订阅页
        return client_name_mapper.get(str(self), _DISABLED_CLIENT)

    def get_account(self, user: Any) -> Any:
        return self.client.get_account(user)

    @property
    def is_enable(self) -> Any:
        return self.client.is_enable()

    @classmethod
    def filter_enable_backends(cls, backends: Any) -> Any:
        """过滤出当前可用的渠道。

        存量订阅数据里可能残留已下线渠道（如 dingtalk）：未知取值只告警跳过，
        不让历史数据打断发布链路；渠道开关检查异常同样跳过该渠道。
        """
        enable_backends = []
        for b in backends:
            try:
                resolved = resolve_backend(b)
                if resolved is None:
                    logger.warning("Unknown notification backend %r in subscription, skip it", b)
                    continue
                if resolved.is_enable:
                    enable_backends.append(b)
            except Exception:  # noqa: BLE001 后端初始化异常一律跳过，不阻断其余渠道
                logger.warning("Check notification backend %s enable state failed, skip it", b, exc_info=True)
        return enable_backends


def load_backend_clients(backend_members: Any = None) -> None:
    """按渠道注册表加载客户端：``backends/<module>.py`` 暴露模块级 ``backend``。

    新增渠道 = ``specs.py`` 加一条 ``ChannelSpec`` + 新增模块文件；消息渲染方法、
    HTML 净化名单、客户端加载均从注册表派生。未登记 spec 的历史渠道仍按枚举值
    作为模块名加载（保持兼容）；单个渠道加载失败只告警跳过，不阻断通知模块启动。
    """
    members = backend_members if backend_members is not None else list(BACKEND)
    for b in members:
        spec = SPEC_BY_CODE.get(str(b))
        module_name = spec.module if spec else str(b)
        try:
            m = importlib.import_module(f".{module_name}", __package__)
        except ImportError:
            logger.warning("Import notification backend %s failed, skip it", module_name, exc_info=True)
            continue
        client = getattr(m, "backend", None)
        if client is None:
            logger.warning("Notification backend module %s has no `backend` attribute, skip it", m.__name__)
            continue
        if spec:
            _validate_spec(spec, client, m.__name__)
        client_name_mapper[b] = client


def _validate_spec(spec: ChannelSpec, client: Any, module_name: str) -> None:
    """注册表与渠道客户端类声明漂移时告警（守护测试会把漂移变成红灯）。"""
    account_field = getattr(client, "account_field", "")
    enable_setting = getattr(client, "is_enable_field_in_settings", "")
    if account_field != spec.account_field or enable_setting != spec.enable_setting:
        logger.warning(
            "Notification channel spec drift for %s (%s): spec(account_field=%r, enable_setting=%r) "
            "!= client(account_field=%r, enable_setting=%r)",
            spec.code,
            module_name,
            spec.account_field,
            spec.enable_setting,
            account_field,
            enable_setting,
        )


load_backend_clients()
