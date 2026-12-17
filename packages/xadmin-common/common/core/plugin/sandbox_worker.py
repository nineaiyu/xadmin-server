#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""沙箱子进程 worker：经 stdin/stdout JSON 协议隔离执行插件目标函数。

协议（父进程 ``common.core.plugin.sandbox.SubprocessSandbox`` 是唯一调用方）::

    stdin  JSON: {"target": "module.path:function", "payload": <JSON>,
                  "memoryMb": 0, "cpuSeconds": 0}
             或 {"target": "module.path:function", "args": [<JSON>, ...],
                  "kwargs": {"name": <JSON>}, "memoryMb": 0, "cpuSeconds": 0}
    stdout JSON: {"ok": true, "value": <JSON>}
                 或 {"ok": false, "error": "...", "errorType": "..."}

调用约定：

- ``target`` 形如 ``module.path:function``（属性链可点分，如 ``module:Class.method``）；
  ``Class.method`` 由 worker 无参构造实例后取绑定方法；
- 请求带 ``args`` / ``kwargs`` 任一字段时按 ``fn(*args, **kwargs)`` 调用（缺省一侧视为空）；
  否则回落旧单参数协议：``payload`` 为 JSON 值，作为唯一位置参数传入，``payload`` 缺省 /
  ``null`` 时不传参（目标须无参可调用）；
- 返回值必须是 JSON 可序列化值；不可序列化值按 ``str(value)`` 落盘（``json.dumps``
  的 ``default=str``），父进程据此拿到字符串表示；
- worker 在调用目标前尽力施加资源限制（POSIX ``resource``：``RLIMIT_AS`` 按
  ``memoryMb``、``RLIMIT_CPU`` 按 ``cpuSeconds``；0 表示不设；非 POSIX 或设置失败
  静默跳过）；
- 目标抛普通异常 → 输出 ``{"ok": false, ...}`` 且退出码 0；目标以 ``os._exit`` /
  信号等方式打崩进程 → 无合法 JSON 输出且退出码非 0，由父进程转为失败结果。

worker 以脚本路径直接执行（不经 ``common.core.plugin`` 包导入），避免子进程因父包
初始化而引入宿主依赖。
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Callable
from typing import Any, cast

_resource: Any
try:  # POSIX 专有模块；Windows 等平台不存在，资源限制安静跳过
    import resource as _resource
except ImportError:  # pragma: no cover - 非 POSIX 运行环境
    _resource = None


def apply_limits(memory_mb: int, cpu_seconds: int) -> None:
    """尽力施加子进程资源硬限制（0 表示不设；``resource`` 不可用时静默跳过）。"""

    if _resource is None:
        return
    limits: list[tuple[int, int]] = []
    if memory_mb > 0:
        limits.append((_resource.RLIMIT_AS, memory_mb * 1024 * 1024))
    if cpu_seconds > 0:
        limits.append((_resource.RLIMIT_CPU, cpu_seconds))
    for kind, value in limits:
        try:
            _soft, hard = _resource.getrlimit(kind)
            limit = value if hard == _resource.RLIM_INFINITY else min(value, hard)
            _resource.setrlimit(kind, (limit, hard))
        except (OSError, ValueError):
            continue


def _split_target(target: str) -> tuple[str, str]:
    module_name, separator, attr_path = target.partition(":")
    module_name = module_name.strip()
    attr_path = attr_path.strip()
    if not separator or not module_name or not attr_path:
        raise ValueError(f"target {target!r} 必须形如 'module.path:function'")
    return module_name, attr_path


def resolve_target(target: str) -> Callable[..., Any]:
    """解析 ``module.path:Attr`` / ``module.path:Class.method`` 为可调用对象。

    ``Class.method`` 形态在属性链中途遇到类时先无参构造实例，再继续取绑定方法；
    其余属性链按 ``getattr`` 逐级解析。
    """

    module_name, attr_path = _split_target(target)
    module = importlib.import_module(module_name)
    parts = attr_path.split(".")
    current: Any = module
    for index, part in enumerate(parts):
        if not part.isidentifier():
            raise ValueError(f"target {target!r} 的属性段 {part!r} 不是合法标识符")
        current = getattr(current, part)
        if isinstance(current, type) and index + 1 < len(parts):
            current = current()
    if not callable(current):
        raise TypeError(f"target {target!r} 解析结果不可调用：{type(current).__name__}")
    return cast(Callable[..., Any], current)


def _non_negative_int(value: Any, label: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"请求字段 {label} 必须是非负整数，得到 {value!r}")
    return value


def _extract_arguments(request: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    """解析调用参数：``args`` / ``kwargs`` 形态优先，否则回落旧单 ``payload`` 形态。"""

    if "args" in request or "kwargs" in request:
        raw_args = request.get("args")
        raw_kwargs = request.get("kwargs")
        if raw_args is None:
            raw_args = []
        if raw_kwargs is None:
            raw_kwargs = {}
        if not isinstance(raw_args, list):
            raise ValueError("请求字段 args 必须是 JSON 数组")
        if not isinstance(raw_kwargs, dict):
            raise ValueError("请求字段 kwargs 必须是 JSON 对象")
        for name in raw_kwargs:
            if not isinstance(name, str):
                raise ValueError("请求字段 kwargs 的键必须是字符串")
        return raw_args, raw_kwargs
    payload = request.get("payload")
    if payload is None:
        return [], {}
    return [payload], {}


def run_request(request: dict[str, Any]) -> dict[str, Any]:
    """执行一次协议请求，返回 ``{"ok": True, "value": ...}``（异常向上抛出由 ``main`` 归一）。"""

    target = request.get("target")
    if not isinstance(target, str) or not target.strip():
        raise ValueError("请求缺少字符串字段 target")
    memory_mb = _non_negative_int(request.get("memoryMb"), "memoryMb")
    cpu_seconds = _non_negative_int(request.get("cpuSeconds"), "cpuSeconds")
    apply_limits(memory_mb, cpu_seconds)
    function = resolve_target(target.strip())
    call_args, call_kwargs = _extract_arguments(request)
    value = function(*call_args, **call_kwargs)
    return {"ok": True, "value": value}


def main() -> int:
    """读取 stdin 请求、执行目标并写出 JSON 响应（普通异常也返回退出码 0）。"""

    try:
        raw = sys.stdin.read()
        request = json.loads(raw) if raw.strip() else {}
        if not isinstance(request, dict):
            raise ValueError("请求顶层必须是 JSON 对象")
        response = run_request(request)
    except Exception as exc:  # noqa: BLE001 worker 边界：目标异常统一转为失败响应，由父进程判定
        response = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "errorType": type(exc).__name__}
    sys.stdout.write(json.dumps(response, ensure_ascii=False, default=str))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
