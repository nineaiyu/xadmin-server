#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""开发工具域对外契约门面（``devtools.contracts``）。

跨 app 消费代码生成器能力统一经此导入：暴露 ``gui``（GUI 适配层）与
``ai_draft``（AI 字段草稿）两个子模块对象。本模块只做 PEP 562 惰性转发，
不复制实现，也不访问数据库。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "ai_draft",  # noqa: F822
    "gui",  # noqa: F822
    "runtime_security_findings",
    "runtime_strict_security_enabled",
]

# 子模块型导出的惰性映射：契约名 -> 子模块路径（返回模块对象本身）
_LAZY_MODULES = {
    "ai_draft": "devtools.services.codegen.ai_draft",
    "gui": "devtools.services.codegen.gui",
}

# 函数型导出的惰性映射：契约名 -> 提供方模块（返回同源对象，不复制实现）
_LAZY_EXPORTS = {
    "runtime_security_findings": "devtools.services.plugin_trust_policy",
    "runtime_strict_security_enabled": "devtools.services.plugin_trust_policy",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    import devtools.services.codegen.ai_draft as ai_draft  # noqa: F401
    import devtools.services.codegen.gui as gui  # noqa: F401
    from devtools.services.plugin_trust_policy import runtime_security_findings as runtime_security_findings
    from devtools.services.plugin_trust_policy import (
        runtime_strict_security_enabled as runtime_strict_security_enabled,
    )


def __getattr__(name: str) -> Any:
    module_path = _LAZY_MODULES.get(name)
    if module_path is not None:
        from importlib import import_module

        return import_module(module_path)
    export_path = _LAZY_EXPORTS.get(name)
    if export_path is not None:
        from importlib import import_module

        return getattr(import_module(export_path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_MODULES) | set(_LAZY_EXPORTS))
