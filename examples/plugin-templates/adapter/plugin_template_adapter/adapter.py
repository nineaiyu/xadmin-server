#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Adapter 适配器示例：能力注册与统一回执。

最小适配器形态：本模板经 ``apps.py::ready()``（宿主源码 Django app 装配）登记能力，
以宿主 app 全权限运行（清单不声明 runtime 权限 / 沙箱）；若后续增加 ``plugin.py``
走运行时，再改用 ``register(ctx)`` 并在清单声明所需 ``permissions`` / ``sandbox``。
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
