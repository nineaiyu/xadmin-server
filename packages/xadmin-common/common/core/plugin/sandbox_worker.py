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
- 可选 ``moduleFile`` / ``moduleSource`` / ``moduleRoot``：按插件入口源码加载目标函数，
  此时 ``target`` 为属性路径（``on_load`` / ``Class.method``）；入口目录与插件根目录
  临时加入 ``sys.path``，入口模块以带 ``__path__`` 的独立 package 名称执行，支持
  ``from .helper import ...`` 与 ``import helper``。``adaptArity=true`` 时按签名适配：
  实参无法绑定时回退无参调用；
- 返回值必须是 JSON 可序列化值；不可序列化值按 ``str(value)`` 落盘（``json.dumps``
  的 ``default=str``），父进程据此拿到字符串表示；
- worker 在调用目标前尽力施加资源限制（POSIX ``resource``：``RLIMIT_AS`` 按
  ``memoryMb``、``RLIMIT_CPU`` 按 ``cpuSeconds``；0 表示不设；非 POSIX 或设置失败
  静默跳过）；
- worker 执行前在 ``sys.meta_path`` 首位安装宿主模块拦截器：静态名单（``common`` 与业务
  app，与持久 worker 一致）并合父进程经 ``XADMIN_SANDBOX_BLOCKED_MODULES`` /
  ``XADMIN_SANDBOX_BLOCKED_ROOTS`` 传入的动态宿主应用顶层名与目录；来源路径落在被禁宿主
  根目录的模块同样拒绝（排除插件 ``moduleRoot``、Python 运行时 / venv / site-packages），
  两个内部环境变量读取后即从 ``os.environ`` 移除；标准库与插件自带 / 测试模块不受影响；
- 目标抛普通异常 → 输出 ``{"ok": false, ...}`` 且退出码 0；目标以 ``os._exit`` /
  信号等方式打崩进程 → 无合法 JSON 输出且退出码非 0，由父进程转为失败结果。

worker 以脚本路径直接执行（不经 ``common.core.plugin`` 包导入），避免子进程因父包
初始化而引入宿主依赖，因此仅依赖标准库；宿主模块拦截常量与
``lifecycle_worker_server._BLOCKED_HOST_MODULES`` 保持同一集合。
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import inspect
import json
import os
import sys
import types
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

_resource: Any
try:  # POSIX 专有模块；Windows 等平台不存在，资源限制安静跳过
    import resource as _resource
except ImportError:  # pragma: no cover - 非 POSIX 运行环境
    _resource = None

#: 子进程目标禁止直接导入的宿主顶层模块（含 common 与业务 app；与持久 worker 同一集合）
_BLOCKED_HOST_MODULES = frozenset(
    {
        "common",
        "system",
        "identity",
        "file",
        "audit",
        "task",
        "dataset",
        "approval",
        "ai",
        "message",
        "notifications",
        "mfa",
        "captcha",
        "integrations",
        "devtools",
        "server",
    }
)
#: 父进程传入动态宿主边界的环境变量（读取后从 ``os.environ`` 移除，避免目标读到内部路径）
HOST_BLOCKED_MODULES_ENV = "XADMIN_SANDBOX_BLOCKED_MODULES"
HOST_BLOCKED_ROOTS_ENV = "XADMIN_SANDBOX_BLOCKED_ROOTS"


def _resolved_root(raw: Any) -> Path | None:
    """把路径 / PathLike 解析为绝对路径（类型非法或解析失败返回 ``None``）。"""
    try:
        return Path(os.fspath(raw)).resolve()
    except (TypeError, ValueError, OSError):
        return None


def _runtime_roots() -> tuple[Path, ...]:
    """Python 运行时 / venv / site-packages 目录（来源校验时排除，避免误伤第三方库）。"""
    raw_roots = [item for item in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix) if item]
    try:
        import site

        raw_roots.extend(str(item) for item in site.getsitepackages())
    except (ImportError, AttributeError, OSError):
        pass
    roots: list[Path] = []
    for entry in raw_roots:
        resolved = _resolved_root(entry)
        if resolved is not None and resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _take_env_list(name: str) -> list[str]:
    """读取并移除内部边界环境变量（``os.pathsep`` 分隔）。"""
    raw = os.environ.pop(name, "")
    if not raw:
        return []
    return [item for item in raw.split(os.pathsep) if item]


def _take_host_guard_env() -> tuple[list[str], list[str]]:
    """取出动态宿主边界（模块顶层名 / 目录）并从 ``os.environ`` 移除内部变量。"""
    modules = [item.strip() for item in _take_env_list(HOST_BLOCKED_MODULES_ENV) if item.strip()]
    roots = _take_env_list(HOST_BLOCKED_ROOTS_ENV)
    return modules, roots


class _HostImportBlocker:
    """阻止子进程目标直接导入宿主模块或宿主目录下的模块（标准库与插件自带模块放行）。"""

    def __init__(
        self,
        blocked_modules: Sequence[str] = (),
        blocked_roots: Sequence[str | os.PathLike[str]] = (),
        excluded_roots: Sequence[str | os.PathLike[str]] = (),
    ) -> None:
        extra = {str(name).strip() for name in blocked_modules if str(name).strip()}
        self._blocked_modules = _BLOCKED_HOST_MODULES | frozenset(extra)
        self._blocked_roots = self._resolve_roots(blocked_roots)
        self._excluded_roots = self._resolve_roots(excluded_roots)
        self._runtime_roots = _runtime_roots()

    @staticmethod
    def _resolve_roots(raw_roots: Sequence[str | os.PathLike[str]]) -> tuple[Path, ...]:
        roots: list[Path] = []
        for raw in raw_roots:
            resolved = _resolved_root(raw)
            if resolved is not None and resolved not in roots:
                roots.append(resolved)
        return tuple(roots)

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        top = fullname.split(".", 1)[0]
        if top in self._blocked_modules:
            raise ImportError(f"子进程沙箱禁止直接导入宿主模块 {fullname}")
        if self._blocked_roots and self._origin_blocked(fullname, path):
            raise ImportError(f"子进程沙箱禁止导入宿主目录下的模块 {fullname}")
        return None

    def _origin_blocked(self, fullname: str, path: Any) -> bool:
        """用标准 ``PathFinder`` 探测解析来源；若落在被禁宿主根目录则拒绝（不执行 loader）。"""
        try:
            spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        except (ImportError, AttributeError, TypeError, ValueError, OSError):
            return False
        if spec is None:
            return False
        for candidate in self._spec_locations(spec):
            resolved = _resolved_root(candidate)
            if resolved is None:
                continue
            if self._within_any(resolved, self._excluded_roots) or self._within_any(resolved, self._runtime_roots):
                continue
            if self._within_any(resolved, self._blocked_roots):
                return True
        return False

    @staticmethod
    def _spec_locations(spec: Any) -> list[Any]:
        locations: list[Any] = []
        origin = getattr(spec, "origin", None)
        if isinstance(origin, str) and origin not in {"built-in", "frozen", "namespace"}:
            locations.append(origin)
        search = getattr(spec, "submodule_search_locations", None)
        if search:
            locations.extend(search)
        return locations

    @staticmethod
    def _within_any(path: Path, roots: tuple[Path, ...]) -> bool:
        return any(path == root or path.is_relative_to(root) for root in roots)


def install_host_import_guard(exclude_roots: Sequence[str | os.PathLike[str]] = ()) -> None:
    """在 ``sys.meta_path`` 首位安装宿主模块导入拦截器（重复调用幂等；同时移除内部边界环境变量）。"""
    modules, roots = _take_host_guard_env()
    if any(isinstance(finder, _HostImportBlocker) for finder in sys.meta_path):
        return
    sys.meta_path.insert(0, _HostImportBlocker(modules, roots, exclude_roots))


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


def _resolve_attr(module: Any, attr_path: str, label: str) -> Callable[..., Any]:
    """按属性链解析可调用对象；中途遇到类先无参构造实例再继续取绑定方法。"""

    parts = attr_path.split(".")
    current: Any = module
    for index, part in enumerate(parts):
        if not part.isidentifier():
            raise ValueError(f"target {label!r} 的属性段 {part!r} 不是合法标识符")
        current = getattr(current, part)
        if isinstance(current, type) and index + 1 < len(parts):
            current = current()
    if not callable(current):
        raise TypeError(f"target {label!r} 解析结果不可调用：{type(current).__name__}")
    return cast(Callable[..., Any], current)


def resolve_target(target: str) -> Callable[..., Any]:
    """解析 ``module.path:Attr`` / ``module.path:Class.method`` 为可调用对象。

    ``Class.method`` 形态在属性链中途遇到类时先无参构造实例，再继续取绑定方法；
    其余属性链按 ``getattr`` 逐级解析。
    """

    module_name, attr_path = _split_target(target)
    module = importlib.import_module(module_name)
    return _resolve_attr(module, attr_path, target)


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


def _resolve_module_paths(request: dict[str, Any]) -> tuple[Path, Path, Path]:
    """解析源码加载入口路径、入口目录与插件根目录（与 ``_load_request_module`` 同口径）。"""
    module_file = _optional_text(request, "moduleFile") or "plugin.py"
    module_root = _optional_text(request, "moduleRoot")
    root = Path(module_root) if module_root else None
    path = Path(module_file)
    if not path.is_absolute() and root is not None and not path.exists():
        path = root / path
    entry_dir = path.parent if str(path.parent) not in ("", ".") else Path.cwd()
    root_dir = root if root is not None else entry_dir
    return path, entry_dir, root_dir


def _load_request_module(request: dict[str, Any]) -> types.ModuleType:
    """按 ``moduleFile`` / ``moduleSource`` 载入插件入口模块（独立 package，支持相对导入）。"""

    sys.dont_write_bytecode = True
    module_source = _optional_text(request, "moduleSource")
    path, entry_dir, root_dir = _resolve_module_paths(request)
    _insert_search_dirs([str(entry_dir), str(root_dir)])
    try:
        text = module_source if module_source is not None else path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"无法读取插件模块 {path}：{exc}") from exc
    module_name = f"_xadmin_sandbox_plugin_{os.getpid()}_{abs(hash(str(path))) % 100000}"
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
    except BaseException:  # noqa: BLE001 worker 边界：清理半初始化模块后上抛由 main 归一（含 SystemExit）
        for name in [item for item in list(sys.modules) if item == module_name or item.startswith(f"{module_name}.")]:
            sys.modules.pop(name, None)
        raise
    return module


def _loads_from_request(request: dict[str, Any]) -> bool:
    return request.get("moduleFile") is not None or request.get("moduleSource") is not None


def _request_excluded_roots(request: dict[str, Any]) -> list[str]:
    """源码加载请求的插件入口 / 根目录（来源校验放行，不因插件落在宿主目录被误拦）。"""
    if not _loads_from_request(request):
        return []
    try:
        _path, entry_dir, root_dir = _resolve_module_paths(request)
    except ValueError:
        return []
    return list(dict.fromkeys([str(entry_dir), str(root_dir)]))


def resolve_request_target(request: dict[str, Any], target: str) -> Callable[..., Any]:
    """解析请求目标：携带 ``moduleFile`` / ``moduleSource`` 时按源码加载后取属性。"""

    if not _loads_from_request(request):
        return resolve_target(target)
    module = _load_request_module(request)
    return _resolve_attr(module, target, target)


def _adapt_arguments(
    function: Callable[..., Any],
    args: list[Any],
    kwargs: dict[str, Any],
) -> tuple[list[Any], dict[str, Any]]:
    """按签名适配实参：传入参数无法绑定时尝试无参调用（否则保持原样让真实 TypeError 暴露）。"""

    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return args, kwargs
    try:
        signature.bind(*args, **kwargs)
        return args, kwargs
    except TypeError:
        try:
            signature.bind()
        except TypeError:
            return args, kwargs
        return [], {}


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
    function = resolve_request_target(request, target.strip())
    call_args, call_kwargs = _extract_arguments(request)
    if request.get("adaptArity"):
        call_args, call_kwargs = _adapt_arguments(function, call_args, call_kwargs)
    value = function(*call_args, **call_kwargs)
    return {"ok": True, "value": value}


def main() -> int:
    """读取 stdin 请求、执行目标并写出 JSON 响应（普通异常也返回退出码 0）。"""

    try:
        raw = sys.stdin.read()
        request = json.loads(raw) if raw.strip() else {}
        if not isinstance(request, dict):
            raise ValueError("请求顶层必须是 JSON 对象")
        if request.get("trustedHostImports") is True:
            _take_host_guard_env()
        else:
            install_host_import_guard(_request_excluded_roots(request))
        response = run_request(request)
    except BaseException as exc:  # noqa: BLE001 worker 边界：目标异常（含 SystemExit）统一转为失败响应，由父进程判定
        response = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "errorType": type(exc).__name__}
    sys.stdout.write(json.dumps(response, ensure_ascii=False, default=str))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
