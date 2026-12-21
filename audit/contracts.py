#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""审计域对外契约门面（``audit.contracts``）。

跨 app 消费审计能力统一经此导入：操作日志 / 登录日志模型、面板登录日志序列化器、
审计写入入口与审计清理实现体。实现落在 ``audit.services``；本模块只做 PEP 562
惰性同源再导出（对象 ``is`` 恒等，不复制实现），避免导入期成环。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "LoginLogSerializer",  # noqa: F822
    "OperationLog",  # noqa: F822
    "UserLoginLog",  # noqa: F822
    "apply_mask",  # noqa: F822
    "apply_masks_with_timeout",  # noqa: F822
    "auto_clean_operation_log",  # noqa: F822
    "custom_pattern_error",  # noqa: F822
    "record",  # noqa: F822
]

# 惰性再导出表：契约名 -> 提供方模块（由 audit.services 的统一契约面承载）
_LAZY_EXPORTS = {
    "LoginLogSerializer": "audit.services",
    "OperationLog": "audit.services",
    "UserLoginLog": "audit.services",
    "apply_mask": "audit.services",
    "apply_masks_with_timeout": "audit.services",
    "auto_clean_operation_log": "audit.services",
    "custom_pattern_error": "audit.services",
    "record": "audit.services",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    from audit.services import LoginLogSerializer as LoginLogSerializer  # noqa: F401
    from audit.services import OperationLog as OperationLog  # noqa: F401
    from audit.services import UserLoginLog as UserLoginLog  # noqa: F401
    from audit.services import apply_mask as apply_mask  # noqa: F401
    from audit.services import apply_masks_with_timeout as apply_masks_with_timeout  # noqa: F401
    from audit.services import auto_clean_operation_log as auto_clean_operation_log  # noqa: F401
    from audit.services import custom_pattern_error as custom_pattern_error  # noqa: F401
    from audit.services import record as record  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        return getattr(import_module(module_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
