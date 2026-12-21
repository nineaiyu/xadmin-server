#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""持久 worker 的 host_call 协议信封：校验请求、调用宿主处理器并构造响应.

worker 内插件经协议通道发送::

    {"type": "host_call", "id": 1, "method": "emit_event", "params": {...}}

宿主在 :meth:`PersistentPluginWorker._wait_response` 读到该行时调用绑定的处理器，并把
结果 / 错误写回 worker 的标准输入::

    {"id": 1, "ok": true, "value": ...}
    {"id": 1, "ok": false, "error": "...", "error_type": "..."}

本模块只做信封形状校验与响应编码，不依赖插件上下文或 worker 进程管理，供宿主侧
worker 句柄与宿主 API 处理器共用。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

#: 宿主调用处理器：入参（方法名, 参数字典），返回值须 JSON 可序列化
HostCallHandler = Callable[[str, dict[str, Any]], Any]


def _error_envelope(call_id: Any, exc: BaseException) -> dict[str, Any]:
    return {
        "id": call_id,
        "ok": False,
        "error": f"{type(exc).__name__}: {exc}",
        "error_type": type(exc).__name__,
    }


def _validate_host_call(message: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    method = message.get("method")
    if not isinstance(method, str) or not method.strip():
        raise ValueError(f"host_call 的 method 必须是非空字符串，得到 {method!r}")
    params = message.get("params")
    if params is None:
        return method, {}
    if not isinstance(params, Mapping):
        raise ValueError("host_call 的 params 必须是 JSON 对象")
    return method, {str(key): value for key, value in params.items()}


def build_host_call_response(handler: HostCallHandler | None, message: Mapping[str, Any]) -> dict[str, Any]:
    """调用宿主处理器并返回 host_call 响应信封（任何异常都转 ``ok=false`` 错误响应）。"""

    call_id = message.get("id")
    try:
        method, params = _validate_host_call(message)
        if handler is None:
            raise RuntimeError(f"插件 worker 未绑定宿主调用处理器，无法执行 {method}")
        return {"id": call_id, "ok": True, "value": handler(method, params)}
    except BaseException as exc:  # noqa: BLE001 宿主回调故障隔离（含 SystemExit）：错误转为 host_call 错误响应，不终止 worker
        return _error_envelope(call_id, exc)


def encode_host_call_response(response: Mapping[str, Any]) -> str:
    """把响应信封编码为单行 JSON（不可序列化值按 ``default=str`` 处理）。"""

    try:
        return json.dumps(dict(response), ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        return json.dumps(_error_envelope(response.get("id"), exc), ensure_ascii=False)
