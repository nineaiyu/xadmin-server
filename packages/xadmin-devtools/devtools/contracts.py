#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""开发工具域对外契约门面（``devtools.contracts``）。

跨 app 消费代码生成器能力统一经此导入：暴露 ``gui``（GUI 适配层）与
``ai_draft``（AI 字段草稿）两个子模块对象，以及运行时插件宿主管理契约
``plugin_runtime_admin``（模块对象 + 常用函数直接导出，供 ``xadmin-market``
等独立官方包经契约缝调用安装 / 授权 / 审计能力）。本模块只做 PEP 562 惰性转发，
不复制实现，也不访问数据库。
"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "ai_draft",  # noqa: F822
    "gui",  # noqa: F822
    "list_installed_packages",
    "list_package_grants",
    "list_runtime_plugins",
    "package_signature_policy",
    "plugin_runtime_admin",  # noqa: F822
    "record_plugin_audit",
    "runtime_install_archive",
    "runtime_remove_archive",
    "runtime_rollback",
    "runtime_security_findings",
    "runtime_status",
    "runtime_strict_security_enabled",
    "runtime_upgrade_archive",
    "set_package_grants",
    "trusted_keys",
]

# 子模块型导出的惰性映射：契约名 -> 子模块路径（返回模块对象本身）
_LAZY_MODULES = {
    "ai_draft": "devtools.services.codegen.ai_draft",
    "gui": "devtools.services.codegen.gui",
    "plugin_runtime_admin": "devtools.services.plugin_runtime_admin",
}

# 函数型导出的惰性映射：契约名 -> 提供方模块（返回同源对象，不复制实现）
_LAZY_EXPORTS = {
    "runtime_security_findings": "devtools.services.plugin_trust_policy",
    "runtime_strict_security_enabled": "devtools.services.plugin_trust_policy",
    "list_installed_packages": "devtools.services.plugin_runtime_admin",
    "list_runtime_plugins": "devtools.services.plugin_runtime_admin",
    "runtime_status": "devtools.services.plugin_runtime_admin",
    "runtime_install_archive": "devtools.services.plugin_runtime_admin",
    "runtime_upgrade_archive": "devtools.services.plugin_runtime_admin",
    "runtime_rollback": "devtools.services.plugin_runtime_admin",
    "runtime_remove_archive": "devtools.services.plugin_runtime_admin",
    "trusted_keys": "devtools.services.plugin_runtime_admin",
    "package_signature_policy": "devtools.services.plugin_runtime_admin",
    "record_plugin_audit": "devtools.services.plugin_runtime_admin",
    "list_package_grants": "devtools.services.plugin_runtime_admin",
    "set_package_grants": "devtools.services.plugin_runtime_admin",
}


if TYPE_CHECKING:
    # 静态类型面显式声明（运行期仍走 PEP 562 惰性解析，避免跨 app 循环导入）
    import devtools.services.codegen.ai_draft as ai_draft  # noqa: F401
    import devtools.services.codegen.gui as gui  # noqa: F401
    import devtools.services.plugin_runtime_admin as plugin_runtime_admin  # noqa: F401
    from devtools.services.plugin_runtime_admin import (
        list_installed_packages as list_installed_packages,
    )
    from devtools.services.plugin_runtime_admin import (
        list_package_grants as list_package_grants,
    )
    from devtools.services.plugin_runtime_admin import (
        list_runtime_plugins as list_runtime_plugins,
    )
    from devtools.services.plugin_runtime_admin import (
        package_signature_policy as package_signature_policy,
    )
    from devtools.services.plugin_runtime_admin import (
        record_plugin_audit as record_plugin_audit,
    )
    from devtools.services.plugin_runtime_admin import (
        runtime_install_archive as runtime_install_archive,
    )
    from devtools.services.plugin_runtime_admin import (
        runtime_remove_archive as runtime_remove_archive,
    )
    from devtools.services.plugin_runtime_admin import (
        runtime_rollback as runtime_rollback,
    )
    from devtools.services.plugin_runtime_admin import (
        runtime_status as runtime_status,
    )
    from devtools.services.plugin_runtime_admin import (
        runtime_upgrade_archive as runtime_upgrade_archive,
    )
    from devtools.services.plugin_runtime_admin import (
        set_package_grants as set_package_grants,
    )
    from devtools.services.plugin_runtime_admin import (
        trusted_keys as trusted_keys,
    )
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
