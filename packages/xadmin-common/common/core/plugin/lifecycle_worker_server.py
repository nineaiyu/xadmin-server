#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""持久子进程 worker 服务端：stdin/stdout JSON lines RPC 执行插件生命周期回调。

协议（宿主侧 :mod:`lifecycle_worker` 是唯一调用方）::

    stdin  JSON line: {"id": 1, "op": "load", "moduleFile": "...", "moduleRoot": "...",
                       "moduleSource": <可选>, "memoryMb": 0, "cpuSeconds": 0}
          JSON line: {"id": 2, "op": "call", "name": "on_enable",
                      "args": [<JSON>], "adaptArity": true}
          JSON line: {"id": 3, "op": "invoke", "function": "search",
                      "args": [<JSON>], "kwargs": {<JSON>}}
          JSON line: {"id": 4, "op": "shutdown"}
    stdout JSON line: {"id": 1, "ok": true, "value": {"callbacks": [...], "pid": ...}}
                      或 {"id": 1, "ok": false, "error": "...", "errorType": "..."}

宿主 API 反向调用（worker 内插件经注入模块 ``xadmin_host`` 主动发起）::

    stdout JSON line: {"type": "host_call", "id": 1, "method": "emit_event",
                       "params": {...}}
    stdin  JSON line: {"id": 1, "ok": true, "value": ...}
                      或 {"id": 1, "ok": false, "error": "...", "errorType": "..."}

``load`` 后在进程内保留入口模块与模块级状态，后续 ``call`` / ``invoke`` 复用同一模块对象
（跨回调状态保留）；``call`` 仅限生命周期回调白名单，``invoke`` 调用入口模块导出的任意
顶层可调用函数（扩展点贡献 / 能力代理的宿主调用入口）；每次回调异常转为失败响应而不终止
工作进程。worker 在 ``load`` 时尽力施加
POSIX 资源限制（``memoryMb`` -> ``RLIMIT_AS``、``cpuSeconds`` -> ``RLIMIT_CPU``，0 表示
不设），把工作目录切到 ``moduleRoot``（快照回滚时为物化快照目录），并把入口目录 /
插件根加入 worker 自身的导入搜索路径；入口模块以带 ``__path__`` 的独立 package 名称
执行。插件代码的 ``print`` 等标准输出被重定向到 stderr，避免污染协议通道。

``load`` 时向 ``sys.modules["xadmin_host"]`` 注入轻量宿主代理模块（仅依赖标准库，不暴露
宿主 ``common.*``），插件可 ``import xadmin_host`` 调用 ``emit_event`` /
``register_extension`` / ``provide_capability`` / ``get_config`` / ``register_menu`` /
``register_route`` 或底层 ``host_call``；代理经协议通道同步等待宿主响应，权限校验与注册
均在宿主进程完成。

worker 以脚本路径直接执行（不经 ``common.core.plugin`` 包导入），避免子进程因父包
初始化而引入宿主依赖。
"""

from __future__ import annotations

import importlib.util
import inspect
import io
import itertools
import json
import os
import sys
import threading
import types
from collections.abc import Callable, Mapping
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
#: 协议通道引用（``main`` 进入主循环时绑定；未启动主循环时 host_call 给出清晰错误）
_PROTO_IN: Any = None
_PROTO_OUT: Any = None
_WRITE_LOCK = threading.Lock()
_HOST_CALL_LOCK = threading.Lock()
_HOST_CALL_SEQ = itertools.count(1)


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


class _HostImportBlocker:
    """阻止子进程插件直接导入宿主 ``common`` 模块（宿主能力统一经 ``xadmin_host`` 代理）。"""

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname == "common" or fullname.startswith("common."):
            raise ImportError(f"子进程插件禁止直接导入宿主模块 {fullname}；请使用 xadmin_host 宿主代理")
        return None


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空字符串")
    return value


def _host_call(method: str, params: dict[str, Any] | None = None) -> Any:
    """向宿主发送一次同步 host_call 并返回结果（失败抛 ``RuntimeError``）。"""

    if _PROTO_IN is None or _PROTO_OUT is None:
        raise RuntimeError("宿主代理不可用：worker 未进入协议主循环（host_call 仅在插件回调运行期可用）")
    _require_text(method, "host_call 的 method")
    payload = {} if params is None else params
    if not isinstance(payload, dict):
        raise TypeError("host_call 的 params 必须是 JSON 对象")
    call_id = next(_HOST_CALL_SEQ)
    try:
        line = json.dumps(
            {"type": "host_call", "id": call_id, "method": method, "params": payload},
            ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"host_call 参数不可 JSON 序列化：{exc}") from exc
    with _HOST_CALL_LOCK:
        with _WRITE_LOCK:
            try:
                _PROTO_OUT.write(line + "\n")
                _PROTO_OUT.flush()
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"写入宿主失败：{exc}") from exc
        while True:
            raw = _PROTO_IN.readline()
            if raw == "":
                raise RuntimeError(f"宿主连接已关闭，host_call {method} 未收到响应")
            if not raw.strip():
                continue
            try:
                response = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"宿主响应非法 JSON：{raw[:200]}") from exc
            if not isinstance(response, dict):
                raise RuntimeError("宿主响应必须是 JSON 对象")
            if response.get("id") != call_id:
                raise RuntimeError(f"宿主响应 id 不匹配：期望 {call_id}，得到 {response.get('id')!r}")
            if response.get("ok") is True:
                return response.get("value")
            error = response.get("error")
            raise RuntimeError(str(error) if error else f"宿主调用 {method} 失败")


def _host_emit_event(name: str, payload: Any = None, version: str = "1") -> int:
    """广播领域事件（宿主权限 ``event.publish``），返回成功投递的订阅方数量。"""

    _require_text(name, "emit_event 的 name")
    _require_text(version, "emit_event 的 version")
    return int(_host_call("emit_event", {"name": name, "payload": payload, "version": version}))


def _host_register_extension(
    point_id: str,
    contribution_id: str,
    handler: str,
    *,
    priority: int = 0,
    version: str = "1",
    metadata: dict[str, Any] | None = None,
    replace: bool = False,
) -> Any:
    """登记扩展点贡献（宿主权限 ``extension.register``；``handler`` 为入口模块顶层函数名）。"""

    _require_text(point_id, "register_extension 的 point_id")
    _require_text(contribution_id, "register_extension 的 contribution_id")
    _require_text(handler, "register_extension 的 handler（入口模块顶层函数名）")
    return _host_call(
        "register_extension",
        {
            "point_id": point_id,
            "contribution_id": contribution_id,
            "handler": handler,
            "priority": priority,
            "version": version,
            "metadata": metadata,
            "replace": replace,
        },
    )


def _host_provide_capability(
    name: str,
    provider: str,
    *,
    version: str = "1",
    metadata: dict[str, Any] | None = None,
    replace: bool = False,
) -> Any:
    """登记能力（宿主权限 ``capability.register``；``provider`` 为入口模块顶层函数名）。"""

    _require_text(name, "provide_capability 的 name")
    _require_text(provider, "provide_capability 的 provider（入口模块顶层函数名）")
    return _host_call(
        "provide_capability",
        {
            "name": name,
            "provider": provider,
            "version": version,
            "metadata": metadata,
            "replace": replace,
        },
    )


def _host_get_config(key: str | None = None, default: Any = None) -> Any:
    """读取插件配置摘要（宿主权限 ``settings.read``）；``key`` 指定时取对应字段或元数据项。"""

    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError("get_config 的 key 必须是非空字符串或 None")
    return _host_call("get_config", {"key": key, "default": default})


def _host_register_menu(
    menus: Any, contribution_id: str | None = None, priority: int = 0, replace: bool = False
) -> Any:
    """登记静态菜单节点贡献（宿主权限 ``extension.register``），返回贡献 id。"""

    if not isinstance(menus, (Mapping, list, tuple)):
        raise ValueError("register_menu 的 menus 必须是 JSON 对象或对象数组")
    if contribution_id is not None:
        _require_text(contribution_id, "register_menu 的 contribution_id")
    normalized = dict(menus) if isinstance(menus, Mapping) else list(menus)
    params = {"menus": normalized, "contribution_id": contribution_id, "priority": priority, "replace": replace}
    return _host_call("register_menu", params)


def _host_register_route(
    pattern: str,
    handler: str,
    methods: list[str] | None = None,
    name: str = "",
    metadata: dict[str, Any] | None = None,
    replace: bool = False,
) -> Any:
    """登记 runtime HTTP 路由（宿主权限 ``route.register``）；``handler`` 为入口模块顶层函数名。"""

    _require_text(pattern, "register_route 的 pattern")
    _require_text(handler, "register_route 的 handler（入口模块顶层函数名）")
    normalized_methods = list(methods) if methods is not None else None
    params = {
        "pattern": pattern,
        "handler": handler,
        "methods": normalized_methods,
        "name": name,
        "metadata": metadata,
        "replace": replace,
    }
    return _host_call("register_route", params)


def _install_host_module() -> None:
    """向 ``sys.modules`` 注入轻量宿主代理模块 ``xadmin_host``（仅标准库，不暴露宿主模块）。"""

    module = types.ModuleType("xadmin_host")
    module.__doc__ = "xadmin 子进程插件的宿主 API 代理（由 worker 注入，所有调用经宿主权限校验）。"
    module.__dict__.update(
        {
            "host_call": _host_call,
            "emit_event": _host_emit_event,
            "register_extension": _host_register_extension,
            "provide_capability": _host_provide_capability,
            "get_config": _host_get_config,
            "register_menu": _host_register_menu,
            "register_route": _host_register_route,
        }
    )
    sys.modules["xadmin_host"] = module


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
    _install_host_module()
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


def _invoke_function(request: dict[str, Any]) -> Any:
    """调用入口模块导出的顶层可调用函数（扩展点贡献 / 能力代理的宿主调用入口）。"""

    name = request.get("function")
    if not isinstance(name, str) or not name:
        raise ValueError(f"请求字段 function 必须是非空字符串，得到 {name!r}")
    if _MODULE is None:
        raise RuntimeError("插件模块尚未加载")
    function = getattr(_MODULE, name, None)
    if not callable(function):
        raise AttributeError(f"插件未导出可调用函数 {name}")
    raw_args = request.get("args")
    if raw_args is None:
        raw_args = []
    if not isinstance(raw_args, list):
        raise ValueError("请求字段 args 必须是 JSON 数组")
    raw_kwargs = request.get("kwargs")
    if raw_kwargs is None:
        raw_kwargs = {}
    if not isinstance(raw_kwargs, dict):
        raise ValueError("请求字段 kwargs 必须是 JSON 对象")
    if not all(isinstance(key, str) for key in raw_kwargs):
        raise ValueError("请求字段 kwargs 的键必须是字符串")
    return function(*list(raw_args), **dict(raw_kwargs))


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
    if op == "invoke":
        return {"id": request_id, "ok": True, "value": _invoke_function(request)}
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

    global _PROTO_IN, _PROTO_OUT
    proto_in = sys.stdin
    proto_out = sys.stdout
    _PROTO_IN = proto_in
    _PROTO_OUT = proto_out
    sys.stdout = sys.stderr
    sys.stdin = io.StringIO("")
    sys.meta_path.insert(0, _HostImportBlocker())
    try:
        while True:
            raw_line = proto_in.readline()
            if raw_line == "":
                break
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
            with _WRITE_LOCK:
                proto_out.write(json.dumps(response, ensure_ascii=False, default=str) + "\n")
                proto_out.flush()
            if isinstance(parsed, dict) and parsed.get("op") == "shutdown":
                break
    finally:
        _PROTO_IN = None
        _PROTO_OUT = None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
