#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件托管辅助：根目录解析、状态文件原子读写、问题序列化与文件快照。

状态文件 ``<root>/.runtime-state.json`` 只记录启用意图（``{"enabled": ["id", ...]}``）：
缺失 / 损坏 / 形状非法一律回退空状态；未知 id 原样保留不删，由 ``host.sync()`` 忽略。
写入采用临时文件 + ``os.replace`` 原子替换，避免进程中途退出留下半截 JSON；
读-改-写经 :func:`state_lock` / :func:`update_state` 以 ``<root>/.runtime-state.lock``
上的跨进程 ``flock`` 串行化，避免多进程并发启停互相覆盖丢失意图。

DB 后端（``db``，见 ``plugin_runtime_control``）把启用意图与代次存到控制面表，
``read_state_for`` / ``write_state_for`` / ``update_state_for`` 按后端分发，
默认后端仍是 ``file`` 以保持既有文件状态与直接构造行为兼容。
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from common.core.package import Problem
from common.core.plugin.lifecycle_errors import error_message, problem_codes

#: 状态文件名（位于运行时插件根目录下）
STATE_FILENAME = ".runtime-state.json"
#: 状态文件跨进程锁文件名（位于运行时插件根目录下）
STATE_LOCK_FILENAME = ".runtime-state.lock"
#: 状态后端环境变量（``file`` / ``db`` / ``auto``，非法值回落 ``auto``）
STATE_BACKEND_ENV = "XADMIN_PLUGIN_RUNTIME_STATE_BACKEND"
#: 状态后端取值：文件状态 / 控制面数据库 / 自动探测
BACKEND_FILE = "file"
BACKEND_DB = "db"
BACKEND_AUTO = "auto"
#: 合法状态后端集合
VALID_STATE_BACKENDS = frozenset({BACKEND_FILE, BACKEND_DB, BACKEND_AUTO})
#: 运行时插件根目录环境变量
RUNTIME_DIR_ENV = "XADMIN_PLUGIN_RUNTIME_DIR"
#: 启动期热加载开关环境变量（值 1/true/yes/on 时启用）
WATCH_ENV = "XADMIN_PLUGIN_RUNTIME_WATCH"
#: 布尔环境变量真值集合
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
#: 快照忽略目录 / 文件（解释器缓存与宿主前端产物不触发重载）
_SNAPSHOT_IGNORED_DIRS = frozenset({"__pycache__", ".git", "node_modules"})
_SNAPSHOT_IGNORED_SUFFIXES = (".pyc", ".pyo")
_SNAPSHOT_IGNORED_NAMES = frozenset({".DS_Store"})


def default_runtime_root() -> Path:
    """默认运行时插件根目录：``XADMIN_PLUGIN_RUNTIME_DIR`` 优先，否则 ``<PROJECT_DIR>/plugins_runtime``."""

    raw = os.environ.get(RUNTIME_DIR_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    from django.conf import settings

    project_dir = str(getattr(settings, "PROJECT_DIR", "") or "").strip()
    base = Path(project_dir) if project_dir else Path.cwd()
    return base / "plugins_runtime"


def state_file(root: Path) -> Path:
    """状态文件路径。"""

    return Path(root) / STATE_FILENAME


def normalize_enabled(values: Iterable[Any]) -> list[str]:
    """规范化启用列表：只保留非空字符串并去重（保持首次出现顺序）。"""

    ordered: list[str] = []
    for item in values:
        if isinstance(item, str) and item and item not in ordered:
            ordered.append(item)
    return ordered


def read_state(root: Path) -> dict[str, Any]:
    """读取状态文件；缺失 / 损坏 / 形状非法一律回退 ``{"enabled": []}``。"""

    path = state_file(root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"enabled": []}
    if not isinstance(raw, dict):
        return {"enabled": []}
    enabled = raw.get("enabled")
    if not isinstance(enabled, list):
        return {"enabled": []}
    return {"enabled": normalize_enabled(enabled)}


def write_state(root: Path, enabled: Iterable[str]) -> None:
    """原子写状态文件（临时文件 + fsync + ``os.replace``；失败清理临时文件）。"""

    payload = {"enabled": normalize_enabled(enabled)}
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    path = state_file(base)
    fd, tmp_name = tempfile.mkstemp(prefix=".runtime-state-", suffix=".tmp", dir=str(base))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextmanager
def state_lock(root: Path) -> Iterator[None]:
    """状态文件跨进程互斥锁（``<root>/.runtime-state.lock`` 上 ``flock(LOCK_EX)``）。

    仅 POSIX 有效；Windows 等无 ``fcntl`` 平台或目录 / 锁文件不可创建时安静降级为
    无锁（保持单进程语义，不阻断状态读写）。``flock`` 随进程退出自动释放，无陈旧锁。
    """

    base = Path(root)
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        yield
        return
    try:
        import fcntl
    except ImportError:  # pragma: no cover - 非 POSIX 平台降级为无锁
        yield
        return
    handle = None
    try:
        handle = open(base / STATE_LOCK_FILENAME, "a+b")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError:
        if handle is not None:
            handle.close()
        yield
        return
    try:
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def update_state(root: Path, mutate: Callable[[list[str]], Iterable[str]]) -> list[str]:
    """在状态锁内读取 → 变换 → 原子写，返回写入后的启用列表（读-改-写原子化）。"""

    with state_lock(root):
        current = read_state(root)["enabled"]
        updated = normalize_enabled(mutate(list(current)))
        write_state(root, updated)
        return updated


def read_state_for(root: Path, backend: str = BACKEND_FILE) -> dict[str, Any]:
    """按状态后端读取启用意图（``db`` 走控制面表，其余走状态文件）。"""

    if backend == BACKEND_DB:
        from devtools.services.plugin_runtime_control import db_read_state

        return db_read_state()
    return read_state(root)


def write_state_for(root: Path, enabled: Iterable[str], backend: str = BACKEND_FILE) -> None:
    """按状态后端写入启用意图（``db`` 走控制面事务写入，其余走原子状态文件）。"""

    if backend == BACKEND_DB:
        from devtools.services.plugin_runtime_control import db_write_state

        db_write_state(enabled)
        return
    write_state(root, enabled)


def update_state_for(
    root: Path,
    mutate: Callable[[list[str]], Iterable[str]],
    backend: str = BACKEND_FILE,
) -> list[str]:
    """按状态后端做读-改-写：``db`` 用控制面行锁 + 代次，其余用文件锁。"""

    if backend == BACKEND_DB:
        from devtools.services.plugin_runtime_control import db_update_state

        return list(db_update_state(mutate)["enabled"])
    return update_state(root, mutate)


def safe_problem(package_id: str, exc: BaseException) -> Problem:
    """把生命周期 / 校验异常转为统一 ``Problem``（优先取异常携带的问题码，兜底 409）。"""

    codes = problem_codes(exc)
    code = codes[0] if codes else "XADM-PKG-409"
    return Problem(code=code, message=error_message(exc), package=package_id)


def problem_dict(problem: Problem) -> dict[str, str]:
    """``Problem`` → JSON 友好字典（空字段省略，与 CLI 输出同口径）。"""

    data: dict[str, str] = {"code": problem.code, "message": problem.message}
    if problem.package:
        data["package"] = problem.package
    if problem.module:
        data["module"] = problem.module
    if problem.path:
        data["path"] = problem.path
    return data


def _stat_entry(path: Path) -> list[int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return [stat.st_mtime_ns, stat.st_size]


def snapshot_files(base: Path) -> dict[str, list[int]]:
    """递归采集目录下文件签名（相对路径 → [mtime_ns, size]）；跳过缓存 / 隐藏垃圾。"""

    files: dict[str, list[int]] = {}
    root = Path(base)
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if any(part in _SNAPSHOT_IGNORED_DIRS for part in relative.parts):
            continue
        if path.name in _SNAPSHOT_IGNORED_NAMES or path.suffix in _SNAPSHOT_IGNORED_SUFFIXES:
            continue
        entry = _stat_entry(path)
        if entry is not None:
            files[relative.as_posix()] = entry
    return files


def snapshot_root(root: Path) -> dict[str, Any]:
    """采集运行时根目录快照：状态文件签名 + 各插件子目录文件签名。"""

    base = Path(root)
    plugins: dict[str, dict[str, list[int]]] = {}
    if base.is_dir():
        for entry in sorted(base.iterdir(), key=lambda item: item.name):
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            plugins[entry.name] = snapshot_files(entry)
    return {"state": _stat_entry(state_file(base)), "plugins": plugins}


def diff_snapshots(previous: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """比较两份根目录快照：返回新增 / 删除 / 修改的插件目录名与状态文件变化。"""

    previous_plugins = previous.get("plugins") or {}
    current_plugins = current.get("plugins") or {}
    previous_names = set(previous_plugins)
    current_names = set(current_plugins)
    added = sorted(current_names - previous_names)
    removed = sorted(previous_names - current_names)
    modified = sorted(
        name for name in previous_names & current_names if previous_plugins.get(name) != current_plugins.get(name)
    )
    state_changed = previous.get("state") != current.get("state")
    return {
        "changed": bool(added or removed or modified or state_changed),
        "added": added,
        "removed": removed,
        "modified": modified,
        "state_changed": state_changed,
    }
