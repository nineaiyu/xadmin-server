#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Adapter 适配器示例：能力注册与统一回执。

最小适配器形态：在 ``apps.py::ready()``（应用装配）或 ``plugin.py::register(ctx)``
（运行时启用）调用 :func:`register_adapter`；清单 ``permissions`` 已声明
``capability.register`` / ``extension.register``，无需路由与模型产物。
"""

from typing import Any

from common.plugin_sdk import register_capability

CAPABILITY_NAME = "plugin_template_adapter.adapter"
PACKAGE_ID = "plugin_template_adapter"


def adapter_handle(payload: Any = None, context: Any = None) -> dict[str, Any]:
    """示例适配器处理函数：返回统一回执结构。"""
    return {"adapter": PACKAGE_ID, "ok": True, "payload": payload}


def register_adapter() -> Any:
    """向宿主登记适配器能力（重复调用幂等：``replace=True``）。"""
    return register_capability(CAPABILITY_NAME, adapter_handle, version="1", package=PACKAGE_ID, replace=True)
