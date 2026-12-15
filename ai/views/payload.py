#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""请求体归一：非对象请求体（JSON 数组 / 标量）按空字典处理。

``request.data`` 在 JSON 数组 / 标量请求体时是 ``list`` / ``str``，直接 ``.get``
会抛 AttributeError 裸奔成 500。各入口统一经本函数取参：非对象体视同空体，
交给端点既有门禁给可读拒绝（与文档问答 / 受限动作 / NL 查数入口同口径）。
"""

from typing import Any


def request_payload(request: Any) -> dict[str, Any]:
    """取请求体字典：非对象请求体返回空字典（不抛异常）。"""
    return request.data if isinstance(request.data, dict) else {}
