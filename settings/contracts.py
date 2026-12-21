#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""系统设置域对外契约门面（``settings.contracts``）。

跨 app 消费密码策略、安全锁定工具与设置页视图/序列化基类统一经此导入；
实现落在 ``settings.services`` / ``settings.utils``（``settings.services`` 已同源
再导出 ``settings.utils`` 的公开面）。本模块只做 PEP 562 惰性同源再导出
（对象 ``is`` 恒等，不复制实现）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "AiAssistantSettingSerializer",  # noqa: F822
    "BaseSettingViewSet",  # noqa: F822
    "LoginBlockUtil",  # noqa: F822
    "LoginIpBlockUtil",  # noqa: F822
    "MFABlockUtils",  # noqa: F822
    "PASSWORD_EXPIRED_MESSAGE",  # noqa: F822
    "RegisterBlockUtil",  # noqa: F822
    "ResetBlockUtil",  # noqa: F822
    "SendVerifyCodeBlockUtil",  # noqa: F822
    "Setting",  # noqa: F822
    "SettingSaveContractMixin",  # noqa: F822
    "build_setting_effective",  # noqa: F822
    "build_test_values",  # noqa: F822
    "check_history_password",  # noqa: F822
    "check_leak_password",  # noqa: F822
    "check_password_rules",  # noqa: F822
    "email_service_ready",  # noqa: F822
    "get_password_check_rules",  # noqa: F822
    "is_password_expired",  # noqa: F822
    "record_password_hash",  # noqa: F822
    "sms_service_ready",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块（settings.utils 相关符号经 settings.services 转发）
_LAZY_EXPORTS = {
    "AiAssistantSettingSerializer": "settings.serializers.ai",
    "BaseSettingViewSet": "settings.views.settings",
    "LoginBlockUtil": "settings.services",
    "LoginIpBlockUtil": "settings.services",
    "MFABlockUtils": "settings.services",
    "PASSWORD_EXPIRED_MESSAGE": "settings.services",
    "RegisterBlockUtil": "settings.services",
    "ResetBlockUtil": "settings.services",
    "SendVerifyCodeBlockUtil": "settings.services",
    "Setting": "settings.models",
    "SettingSaveContractMixin": "settings.serializers.contract",
    "build_setting_effective": "settings.services",
    "build_test_values": "settings.utils.test_connection",
    "check_history_password": "settings.services",
    "check_leak_password": "settings.services",
    "check_password_rules": "settings.services",
    "email_service_ready": "settings.services",
    "get_password_check_rules": "settings.services",
    "is_password_expired": "settings.services",
    "record_password_hash": "settings.services",
    "sms_service_ready": "settings.services",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from settings.models import Setting as Setting  # noqa: F401
    from settings.serializers.ai import AiAssistantSettingSerializer as AiAssistantSettingSerializer  # noqa: F401
    from settings.serializers.contract import SettingSaveContractMixin as SettingSaveContractMixin  # noqa: F401
    from settings.services import PASSWORD_EXPIRED_MESSAGE as PASSWORD_EXPIRED_MESSAGE  # noqa: F401
    from settings.services import LoginBlockUtil as LoginBlockUtil  # noqa: F401
    from settings.services import LoginIpBlockUtil as LoginIpBlockUtil  # noqa: F401
    from settings.services import MFABlockUtils as MFABlockUtils  # noqa: F401
    from settings.services import RegisterBlockUtil as RegisterBlockUtil  # noqa: F401
    from settings.services import ResetBlockUtil as ResetBlockUtil  # noqa: F401
    from settings.services import SendVerifyCodeBlockUtil as SendVerifyCodeBlockUtil  # noqa: F401
    from settings.services import build_setting_effective as build_setting_effective  # noqa: F401
    from settings.services import check_history_password as check_history_password  # noqa: F401
    from settings.services import check_leak_password as check_leak_password  # noqa: F401
    from settings.services import check_password_rules as check_password_rules  # noqa: F401
    from settings.services import email_service_ready as email_service_ready  # noqa: F401
    from settings.services import get_password_check_rules as get_password_check_rules  # noqa: F401
    from settings.services import is_password_expired as is_password_expired  # noqa: F401
    from settings.services import record_password_hash as record_password_hash  # noqa: F401
    from settings.services import sms_service_ready as sms_service_ready  # noqa: F401
    from settings.utils.test_connection import build_test_values as build_test_values  # noqa: F401
    from settings.views.settings import BaseSettingViewSet as BaseSettingViewSet  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
