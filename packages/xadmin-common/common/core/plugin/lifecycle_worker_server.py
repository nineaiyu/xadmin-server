#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""持久子进程 worker 服务端：stdin/stdout JSON lines RPC 执行插件生命周期回调。

协议（宿主侧 :mod:`lifecycle_worker` 是唯一调用方）::

    stdin  JSON line: {"id": 1, "op": "load", "moduleFile": "...", "moduleRoot": "...",
                       "moduleSource": <可选>, "memoryMb": 0, "cpuSeconds": 0}
          JSON line: {"id": 2, "op": "call", "name": "on_enable",
                      "args": [<JSON>], "adaptArity": true}
          JSON line: {"id": 3, "op": "shutdown"}
    stdout JSON line: {"id": 1, "ok": true, "value": {"callbacks": [...], "pid": ...}}
                      或 {"id": 1, "ok": false, "error": "...", "errorType": "..."}

``load`` 后在进程内保留入口模块与模块级状态，后续 ``call`` 复用同一模块对象（跨回调
状态保留）；每次回调异常转为失败响应而不终止工作进程。worker 在 ``load`` 时尽力施加
POSIX 资源限制（``memoryMb`` -> ``RLIMIT_AS``、``cpuSeconds`` -> ``RLIMIT_CPU``，0 表示
不设），把工作目录切到 ``moduleRoot``（快照回滚时为物化快照目录），并把入口目录 /
插件根加入 worker 自身的导入搜索路径；入口模块以带 ``__path__`` 的独立 package 名称
执行。插件代码的 ``print`` 等标准输出被重定向到 stderr，避免污染协议通道。

worker 以脚本路径直接执行（不经 ``common.core.plugin`` 包导入），避免子进程因父包
初始化而引入宿主依赖。
"""

from __future__ import annotations

import importlib.util
import inspect
import io
import json
import os
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

_resource: Any
try:  # POSIX 专有模块；Windows 等平台不存在，资源限制安静跳过
    import resource as _resource
except ImportError:  # pragma: no cover - 非 POSIX 运行环境
    _resource = None

#: 可调用的生命周期回调名
CALLBACK_NAMES = ("on_load", "on_enable", "on_disable", "on_unload", "handle_hook")

_MODULE: types.ModuleType | None = None


def apply_limits(memory_mb: int, cpu_seconds: int) -> None:
    """尽力施加 worker 进程资源硬限制（0 表示不设；``resource`` 不可用时静默跳过）。"""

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


def _non_negative_int(value: Any, label: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"请求字段 {label} 必须是非负整数，得到 {value!r}")
    return value


def _optional_text(request: dict[str, Any], field: str) -> str | None:
    value = request.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"请求字段 {field} 必须是字符串")
    return value


def _insert_search_dirs(dirs: list[str]) -> None:
    ordered: list[str] = []
    for entry in dirs:
        if entry and entry not in ordered:
            ordered.append(entry)
    for entry in reversed(ordered):
        if entry not in sys.path:
            sys.path.insert(0, entry)


def _load_module(request: dict[str, Any]) -> dict[str, Any]:
    """加载插件入口源码并保留模块对象（后续回调复用同一模块与模块级状态）。"""

    global _MODULE
    sys.dont_write_bytecode = True
    memory_mb = _non_negative_int(request.get("memoryMb"), "memoryMb")
    cpu_seconds = _non_negative_int(request.get("cpuSeconds"), "cpuSeconds")
    apply_limits(memory_mb, cpu_seconds)
    module_file = _optional_text(request, "moduleFile") or "plugin.py"
    module_source = _optional_text(request, "moduleSource")
    module_root = _optional_text(request, "moduleRoot")
    root = Path(module_root) if module_root else None
    path = Path(module_file)
    if not path.is_absolute() and root is not None and not path.exists():
        path = root / path
    entry_dir = path.parent if str(path.parent) not in ("", ".") else Path.cwd()
    root_dir = root if root is not None else entry_dir
    if root_dir.is_dir():
        os.chdir(root_dir)
    _insert_search_dirs([str(entry_dir), str(root_dir)])
    try:
        text = module_source if module_source is not None else path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"无法读取插件模块 {path}：{exc}") from exc
    module_name = f"_xadmin_lifecycle_plugin_{os.getpid()}"
    spec = importlib.util.spec_from_file_location(
        module_name,
        str(path),
        submodule_search_locations=[str(entry_dir)],
    )
    module = importlib.util.module_from_spec(spec) if spec is not None else types.ModuleType(module_name)
    module.__file__ = str(path)
    module.__package__ = module_name
    module.__path__ = [str(entry_dir)]
    sys.modules[module_name] = module
    try:
        exec(compile(text, str(path), "exec"), module.__dict__)  # noqa: S102 插件源码按约定动态加载
    except Exception:  # noqa: BLE001 worker 边界：清理半初始化模块后上抛由调用方归一
        for name in [item for item in list(sys.modules) if item == module_name or item.startswith(f"{module_name}.")]:
            sys.modules.pop(name, None)
        raise
    _MODULE = module
    callbacks = [name for name in CALLBACK_NAMES if callable(getattr(module, name, None))]
    return {"callbacks": callbacks, "pid": os.getpid()}


def _adapt_arguments(
    function: Callable[..., Any],
    args: list[Any],
) -> list[Any]:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return args
    try:
        signature.bind(*args)
        return args
    except TypeError:
        try:
            signature.bind()
        except TypeError:
            return args
        return []


def _call_callback(request: dict[str, Any]) -> Any:
    name = request.get("name")
    if not isinstance(name, str) or name not in CALLBACK_NAMES:
        raise ValueError(f"未知回调名：{name!r}")
    if _MODULE is None:
        raise RuntimeError("插件模块尚未加载")
    function = getattr(_MODULE, name, None)
    if not callable(function):
        raise AttributeError(f"插件未导出回调 {name}")
    raw_args = request.get("args")
    if raw_args is None:
        raw_args = []
    if not isinstance(raw_args, list):
        raise ValueError("请求字段 args 必须是 JSON 数组")
    args = list(raw_args)
    if request.get("adaptArity"):
        args = _adapt_arguments(function, args)
    return function(*args)


def handle_request(request: object) -> dict[str, Any]:
    """执行单条协议请求（返回响应 dict，不写协议通道）。"""

    if not isinstance(request, dict):
        raise ValueError("请求顶层必须是 JSON 对象")
    request_id = request.get("id")
    op = request.get("op")
    if op == "load":
        return {"id": request_id, "ok": True, "value": _load_module(request)}
    if op == "call":
        return {"id": request_id, "ok": True, "value": _call_callback(request)}
    if op == "shutdown":
        return {"id": request_id, "ok": True, "value": {"pid": os.getpid()}}
    raise ValueError(f"未知操作 op={op!r}")


def _error_response(request_id: Any, exc: Exception) -> dict[str, Any]:
    return {
        "id": request_id,
        "ok": False,
        "error": f"{type(exc).__name__}: {exc}",
        "errorType": type(exc).__name__,
    }


def main() -> int:
    """读取 stdin JSON lines、执行请求并逐行写回响应。"""

    proto_in = sys.stdin
    proto_out = sys.stdout
    sys.stdout = sys.stderr
    sys.stdin = io.StringIO("")
    for raw_line in proto_in:
        if not raw_line.strip():
            continue
        request_id: Any = None
        parsed: Any = None
        try:
            parsed = json.loads(raw_line)
            if isinstance(parsed, dict):
                request_id = parsed.get("id")
            response = handle_request(parsed)
        except Exception as exc:  # noqa: BLE001 worker 边界：单请求异常转为失败响应继续服务
            response = _error_response(request_id, exc)
        proto_out.write(json.dumps(response, ensure_ascii=False, default=str) + "\n")
        proto_out.flush()
        if isinstance(parsed, dict) and parsed.get("op") == "shutdown":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
