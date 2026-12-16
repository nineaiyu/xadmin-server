#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""多因子认证域对外契约门面（``mfa.contracts``）。

跨 app 消费登录 MFA 与敏感操作二次验证能力统一经此导入；实现落在
``mfa.services``。本模块只做 PEP 562 惰性同源再导出（对象 ``is`` 恒等，不复制实现）。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "check_user_mfa_code",  # noqa: F822
    "clear_recovery_codes",  # noqa: F822
    "ensure_user_confirmed",  # noqa: F822
    "generate_login_mfa_token",  # noqa: F822
    "get_login_mfa_methods",  # noqa: F822
    "is_login_mfa_required",  # noqa: F822
    "is_method_binding_allowed",  # noqa: F822
    "send_user_mfa_code",  # noqa: F822
    "validate_login_mfa_token",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块
_LAZY_EXPORTS = {
    "check_user_mfa_code": "mfa.services",
    "clear_recovery_codes": "mfa.services",
    "ensure_user_confirmed": "mfa.services",
    "generate_login_mfa_token": "mfa.services",
    "get_login_mfa_methods": "mfa.services",
    "is_login_mfa_required": "mfa.services",
    "is_method_binding_allowed": "mfa.services",
    "send_user_mfa_code": "mfa.services",
    "validate_login_mfa_token": "mfa.services",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from mfa.services import check_user_mfa_code as check_user_mfa_code  # noqa: F401
    from mfa.services import clear_recovery_codes as clear_recovery_codes  # noqa: F401
    from mfa.services import ensure_user_confirmed as ensure_user_confirmed  # noqa: F401
    from mfa.services import generate_login_mfa_token as generate_login_mfa_token  # noqa: F401
    from mfa.services import get_login_mfa_methods as get_login_mfa_methods  # noqa: F401
    from mfa.services import is_login_mfa_required as is_login_mfa_required  # noqa: F401
    from mfa.services import is_method_binding_allowed as is_method_binding_allowed  # noqa: F401
    from mfa.services import send_user_mfa_code as send_user_mfa_code  # noqa: F401
    from mfa.services import validate_login_mfa_token as validate_login_mfa_token  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
