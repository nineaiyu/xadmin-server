#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""Plugin Template Adapter 适配器示例：自定义扩展点定义与贡献。

最小适配器形态：本模板经 ``apps.py::ready()``（宿主源码 Django app 装配）定义扩展点并登记
贡献，以宿主 app 全权限运行（清单不声明 runtime 权限 / 沙箱）；若后续增加 ``plugin.py``
走运行时，再改用 ``register(ctx)`` 并在清单声明所需 ``permissions`` / ``sandbox``。
"""

from typing import Any

from common.plugin_sdk import get_extension_hub

EXTENSION_POINT_ID = "plugin_template_adapter.adapter"
PACKAGE_ID = "plugin_template_adapter"


def adapter_handle(payload: Any = None, context: Any = None) -> dict[str, Any]:
    """示例适配器处理函数：返回统一回执结构。"""
    return {"adapter": PACKAGE_ID, "ok": True, "payload": payload}


def register_adapter() -> Any:
    """向宿主定义示例扩展点并登记贡献（重复调用幂等：``replace=True``）。"""
    hub = get_extension_hub()
    hub.registry.define(
        EXTENSION_POINT_ID,
        category="adapter",
        description="Plugin Template Adapter 适配器扩展点",
        metadata={"contract": "provider(payload=None, context=None) -> dict"},
        replace=True,
    )
    return hub.register(
        EXTENSION_POINT_ID,
        f"{PACKAGE_ID}.adapter",
        adapter_handle,
        package=PACKAGE_ID,
        replace=True,
    )
