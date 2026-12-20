#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""子进程 worker 的宿主导入边界共享常量与纯标准库拦截器.

持久 worker（``lifecycle_worker_server.py``）与一次性子进程沙箱（``sandbox_worker.py``）
都以脚本路径直接执行、不导入 ``common`` 包，因此宿主导入黑名单与来源路径判定集中在本纯
标准库模块，两边以「包内相对导入，脚本模式回退同目录绝对导入」的方式共用同一份来源。

拦截口径：

- 宿主内核与工程装配（``common`` / ``server``）按名始终禁止；
- 宿主业务 app 名（``HOST_APP_MODULES``，含 ``dataset`` / ``ai`` 这类通用名）**按来源
  路径**判定：解析到宿主内部目录（``blocked_roots``）才拒绝，site-packages / venv 里的
  同名第三方库与插件自带模块放行；
- 运行期动态发现的宿主 app 顶层名（不在静态通用名集合内）按名拦截，并同样受来源路径
  校验兜底。
"""

from __future__ import annotations

import importlib.machinery
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

#: 宿主内核与工程装配模块：始终按名拦截（无论来源路径）
ALWAYS_BLOCKED_MODULES = frozenset({"common", "server"})
#: 宿主业务 app 顶层名（含通用名）：按来源路径判定，避免误伤同名第三方库
HOST_APP_MODULES = frozenset(
    {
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
        "settings",
        "integrations",
        "devtools",
        "demo",
        "demo_seed",
    }
)
#: 子进程插件禁止直接导入的宿主顶层模块全集（含 common 与业务 app）
BLOCKED_HOST_MODULES = ALWAYS_BLOCKED_MODULES | HOST_APP_MODULES


def resolved_root(raw: Any) -> Path | None:
    """把路径 / PathLike 解析为绝对路径（类型非法或解析失败返回 ``None``）。"""
    try:
        return Path(os.fspath(raw)).resolve()
    except (TypeError, ValueError, OSError):
        return None


def runtime_roots() -> tuple[Path, ...]:
    """Python 运行时 / venv / site-packages 目录（来源校验时排除，避免误伤第三方库）。"""
    raw_roots = [item for item in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix) if item]
    try:
        import site

        raw_roots.extend(str(item) for item in site.getsitepackages())
    except (ImportError, AttributeError, OSError):
        pass
    roots: list[Path] = []
    for entry in raw_roots:
        resolved = resolved_root(entry)
        if resolved is not None and resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def within_any(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


def spec_locations(spec: Any) -> list[Any]:
    locations: list[Any] = []
    origin = getattr(spec, "origin", None)
    if isinstance(origin, str) and origin not in {"built-in", "frozen", "namespace"}:
        locations.append(origin)
    search = getattr(spec, "submodule_search_locations", None)
    if search:
        locations.extend(search)
    return locations


def origin_blocked(
    fullname: str,
    path: Any,
    *,
    blocked_roots: tuple[Path, ...],
    excluded_roots: tuple[Path, ...],
    runtime: tuple[Path, ...],
) -> bool:
    """标准 ``PathFinder`` 探测解析来源；落在被禁宿主根目录（且非放行 / 运行时目录）即拒绝."""
    if not blocked_roots:
        return False
    try:
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
    except (ImportError, AttributeError, TypeError, ValueError, OSError):
        return False
    if spec is None:
        return False
    for candidate in spec_locations(spec):
        resolved = resolved_root(candidate)
        if resolved is None:
            continue
        if within_any(resolved, excluded_roots) or within_any(resolved, runtime):
            continue
        if within_any(resolved, blocked_roots):
            return True
    return False


class HostImportBlocker:
    """阻止子进程插件 / 目标直接导入宿主模块或宿主目录下同名模块的 ``sys.meta_path`` 拦截器."""

    def __init__(
        self,
        blocked_modules: Sequence[str] = (),
        blocked_roots: Sequence[str | os.PathLike[str]] = (),
        excluded_roots: Sequence[str | os.PathLike[str]] = (),
    ) -> None:
        extra = {str(name).strip() for name in blocked_modules if str(name).strip()}
        # 静态通用宿主 app 名改为按来源路径判定；动态发现的其他宿主 app 名仍按名拦截
        self._name_blocked = ALWAYS_BLOCKED_MODULES | (extra - HOST_APP_MODULES)
        self._blocked_roots = self._resolve_roots(blocked_roots)
        self._excluded_roots = self._resolve_roots(excluded_roots)
        self._runtime_roots = runtime_roots()

    @staticmethod
    def _resolve_roots(raw_roots: Sequence[str | os.PathLike[str]]) -> tuple[Path, ...]:
        roots: list[Path] = []
        for raw in raw_roots:
            resolved = resolved_root(raw)
            if resolved is not None and resolved not in roots:
                roots.append(resolved)
        return tuple(roots)

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        top = fullname.split(".", 1)[0]
        if top in self._name_blocked:
            raise ImportError(f"子进程禁止直接导入宿主模块 {fullname}；请使用 xadmin_host 宿主代理")
        if origin_blocked(
            fullname,
            path,
            blocked_roots=self._blocked_roots,
            excluded_roots=self._excluded_roots,
            runtime=self._runtime_roots,
        ):
            raise ImportError(f"子进程禁止导入宿主目录下的模块 {fullname}")
        return None


#: 父进程传入动态宿主边界的环境变量（worker 读取后从 ``os.environ`` 移除，避免插件读到内部路径）
HOST_BLOCKED_MODULES_ENV = "XADMIN_SANDBOX_BLOCKED_MODULES"
HOST_BLOCKED_ROOTS_ENV = "XADMIN_SANDBOX_BLOCKED_ROOTS"


def _plugin_search_index() -> int:
    """返回可插入插件搜索目录的位置：标准库之后、site-packages 之前（不遮蔽标准库）."""
    import sysconfig

    stdlib_roots: list[Path] = []
    for key in ("stdlib", "platstdlib"):
        raw = sysconfig.get_path(key)
        resolved = resolved_root(raw) if raw else None
        if resolved is not None and resolved not in stdlib_roots:
            stdlib_roots.append(resolved)
    index = 1
    for position in range(1, len(sys.path)):
        raw = sys.path[position]
        if not raw:
            continue
        candidate = Path(raw)
        resolved = resolved_root(raw)
        if resolved is None:
            break
        is_stdlib = any(resolved == root or resolved.is_relative_to(root) for root in stdlib_roots)
        is_zip = candidate.suffix == ".zip" and any(candidate.parent == root.parent for root in stdlib_roots)
        if not is_stdlib and not is_zip:
            break
        index = position + 1
    return min(index, len(sys.path))


def append_search_dirs(dirs: list[str]) -> None:
    """把插件入口 / 根目录插入到标准库之后（不遮蔽标准库；优先于宿主 editable / 第三方路径）."""
    ordered: list[str] = []
    for entry in dirs:
        if entry and entry not in ordered:
            ordered.append(entry)
    index = _plugin_search_index()
    for offset, entry in enumerate(ordered):
        if entry not in sys.path:
            sys.path.insert(index + offset, entry)
