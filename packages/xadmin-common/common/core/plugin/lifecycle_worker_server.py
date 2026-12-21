#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""持久子进程 worker 服务端：stdin/stdout JSON lines RPC 执行插件生命周期回调。

协议（宿主侧 :mod:`lifecycle_worker` 是唯一调用方）为 ``load`` / ``call`` / ``invoke`` /
``shutdown`` 四类请求与宿主 API 反向调用 ``host_call`` 响应；``load`` 后在进程内保留入口
模块与模块级状态（跨回调状态保留），``call`` 仅限生命周期回调白名单，``invoke`` 调用入口
模块导出的任意顶层可调用函数；单请求异常转为失败响应而不终止 worker。

``load`` 时尽力施加 POSIX 资源限制（``memory_mb`` -> ``RLIMIT_AS``，0 表示不设；持久 worker
不施加累计 ``RLIMIT_CPU``，单次调用由宿主墙钟超时约束），把工作目录切到 ``module_root`` 并把
入口目录 / 插件根追加到 worker 自身导入搜索路径（不遮蔽标准库）；同时向
``sys.modules["xadmin_host"]`` 注入轻量宿主代理模块（仅依赖标准库），插件经它调用宿主能力
（权限校验与注册均在宿主进程完成）。标准输出被重定向到 stderr 避免污染协议通道；插件禁止
直接导入宿主模块（``common`` / ``server`` 按名拦截，宿主业务 app 按来源路径拦截，与
``host_import_boundary.py`` 共享同一来源）。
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
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:  # 包导入（测试 / 宿主 import）
    from . import host_import_boundary as _boundary
    from .lifecycle_worker_host import build_host_module as _build_host_module
except ImportError:  # 脚本执行（worker 以脚本路径直接拉起，不导入 common 包）
    import host_import_boundary as _boundary  # type: ignore[no-redef]
    from lifecycle_worker_host import build_host_module as _build_host_module  # type: ignore[no-redef]

_BLOCKED_HOST_MODULES = _boundary.BLOCKED_HOST_MODULES
HOST_BLOCKED_MODULES_ENV = _boundary.HOST_BLOCKED_MODULES_ENV
HOST_BLOCKED_ROOTS_ENV = _boundary.HOST_BLOCKED_ROOTS_ENV
_HostImportBlocker = _boundary.HostImportBlocker
_append_search_dirs = _boundary.append_search_dirs

_resource: Any
try:  # POSIX 专有模块；Windows 等平台不存在，资源限制安静跳过
    import resource as _resource
except ImportError:  # pragma: no cover - 非 POSIX 运行环境
    _resource = None

#: 可调用的生命周期回调名
CALLBACK_NAMES = (
    "on_load",
    "on_enable",
    "on_disable",
    "on_unload",
    "on_activate",
    "on_deactivate",
    "handle_hook",
)

_MODULE: types.ModuleType | None = None
#: 协议通道引用（``main`` 进入主循环时绑定；未启动主循环时 host_call 给出清晰错误）
_PROTO_IN: Any = None
_PROTO_OUT: Any = None
_WRITE_LOCK = threading.Lock()
_HOST_CALL_LOCK = threading.Lock()
_HOST_CALL_SEQ = itertools.count(1)


def apply_limits(memory_mb: int, cpu_seconds: int = 0) -> None:
    """尽力施加 worker 进程资源硬限制（0 表示不设；``resource`` 不可用时静默跳过）.

    持久 worker 是长驻进程，**不施加**累计 ``RLIMIT_CPU``（累计 CPU 配额会随时间杀死长驻
    worker，单次调用改由宿主墙钟超时约束）；仅 ``memory_mb > 0`` 时施加 ``RLIMIT_AS``。
    ``cpu_seconds`` 参数保留兼容但忽略。
    """

    if _resource is None:
        return
    if memory_mb <= 0:
        return
    try:
        _soft, hard = _resource.getrlimit(_resource.RLIMIT_AS)
        value = memory_mb * 1024 * 1024
        limit = value if hard == _resource.RLIM_INFINITY else min(value, hard)
        _resource.setrlimit(_resource.RLIMIT_AS, (limit, hard))
    except (OSError, ValueError):
        pass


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
    _append_search_dirs(dirs)


def _take_env_list(name: str) -> list[str]:
    raw = os.environ.pop(name, "")
    if not raw:
        return []
    return [item for item in raw.split(os.pathsep) if item]


def _install_host_import_guard() -> None:
    """安装宿主模块导入拦截器（读取并移除内部边界环境变量）。"""
    modules = [item.strip() for item in _take_env_list(HOST_BLOCKED_MODULES_ENV) if item.strip()]
    roots = _take_env_list(HOST_BLOCKED_ROOTS_ENV)
    if any(isinstance(finder, _HostImportBlocker) for finder in sys.meta_path):
        return
    sys.meta_path.insert(0, _HostImportBlocker(modules, roots))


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


def _install_host_module() -> None:
    """向 ``sys.modules`` 注入轻量宿主代理模块 ``xadmin_host``（仅标准库，不暴露宿主模块）."""

    def _call(method: str, params: dict[str, Any] | None = None) -> Any:
        # 动态解析模块级 ``_host_call``，保持测试 monkeypatch 生效
        return _host_call(method, params)

    sys.modules["xadmin_host"] = _build_host_module(_call)


def _load_module(request: dict[str, Any]) -> dict[str, Any]:
    """加载插件入口源码并保留模块对象（后续回调复用同一模块与模块级状态）。"""

    global _MODULE
    sys.dont_write_bytecode = True
    memory_mb = _non_negative_int(request.get("memory_mb"), "memory_mb")
    cpu_seconds = _non_negative_int(request.get("cpu_seconds"), "cpu_seconds")
    apply_limits(memory_mb, cpu_seconds)
    module_file = _optional_text(request, "module_file") or "plugin.py"
    module_source = _optional_text(request, "module_source")
    module_root = _optional_text(request, "module_root")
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
    except BaseException:  # noqa: BLE001 worker 边界：清理半初始化模块后上抛由调用方归一（含 SystemExit）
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
    if request.get("adapt_arity"):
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


def _error_response(request_id: Any, exc: BaseException) -> dict[str, Any]:
    return {
        "id": request_id,
        "ok": False,
        "error": f"{type(exc).__name__}: {exc}",
        "error_type": type(exc).__name__,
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
    _install_host_import_guard()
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
            except BaseException as exc:  # noqa: BLE001 worker 边界：单请求异常（含 SystemExit）转为失败响应继续服务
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
