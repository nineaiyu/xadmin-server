from typing import Any

from django.conf import settings

from common.contracts import SMS as SmsClient
from common.utils import get_logger

from .base import BackendBase

logger = get_logger(__name__)


class SMS(BackendBase):
    """短信通知渠道（模板短信）。

    与邮件/站内信不同，短信服务商只接受预审批模板：通知正文以
    「通知模板 + 单变量」（SMS_NOTIFY_TEMPLATE_PARAM_KEY，默认 content）发送。
    渠道开关（SMS_ENABLED）开启但签名/模板未配置时，is_enable 返回 False，
    发送链路自动降级跳过，不影响其他渠道。
    """

    account_field = "phone"
    is_enable_field_in_settings = "SMS_ENABLED"
    requires_integrations = True

    def __init__(self) -> None:
        # 注意：本模块类名 SMS 遮蔽同名契约符号，契约客户端以 SmsClient 别名导入，
        # 避免递归实例化自身导致 send_msg 调用 self.client.send_sms 时报 AttributeError
        self._client: Any = None

    @property
    def client(self) -> Any:
        """懒实例化 SDK 客户端：组件被摘除时 is_enable() 已判不可用，构造期不触碰空实现。"""
        if self._client is None:
            self._client = SmsClient()
        return self._client

    @classmethod
    def get_notify_template_config(cls) -> Any:
        """通知短信的签名/模板配置；未配置返回 None（渠道自动降级为不可用）。"""
        sign_name = getattr(settings, "SMS_NOTIFY_SIGN_NAME", "")
        template_code = getattr(settings, "SMS_NOTIFY_TEMPLATE_CODE", "")
        if not (sign_name and template_code):
            return None
        return {
            "sign_name": sign_name,
            "template_code": template_code,
            "template_param": {getattr(settings, "SMS_NOTIFY_TEMPLATE_PARAM_KEY", "content"): ""},
        }

    @classmethod
    def is_enable(cls) -> Any:
        if not super().is_enable():
            return False
        return cls.get_notify_template_config() is not None

    def send_msg(self, users: Any, message: Any, subject: Any = "", **kwargs: Any) -> Any:
        if not self.is_enable():
            logger.warning("SMS notify template is not configured, skip sms channel")
            return
        accounts, __, __ = self.get_accounts(users)
        if not accounts:
            return
        template_config = self.get_notify_template_config()
        template_param = dict(template_config["template_param"])
        param_key = next(iter(template_param), "content")
        template_param[param_key] = message
        return self.client.send_sms(
            accounts, template_config["sign_name"], template_config["template_code"], template_param
        )


backend = SMS
