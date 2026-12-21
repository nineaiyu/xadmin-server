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
另提供 watcher 统计 / 抖动辅助与授权账本读取降级状态（进程内、线程安全）。
"""

from __future__ import annotations

import importlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common.core.package import Problem
from common.core.plugin.lifecycle_errors import error_message, problem_codes

#: watcher 轮询间隔抖动环境变量（取值 0~1；0 关闭抖动）
WATCH_JITTER_ENV = "XADMIN_PLUGIN_RUNTIME_WATCH_JITTER"
#: 默认抖动比例（±10% 间隔，避免多进程同一时刻集中扫描）
DEFAULT_JITTER_RATIO = 0.1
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


def extension_counts(extensions: list[dict[str, Any]]) -> dict[str, int]:
    """扩展点贡献计数（point_id → 贡献数，升序键便于稳定输出）。"""
    counts: dict[str, int] = {}
    for item in extensions:
        point_id = str(item.get("point_id") or "")
        if point_id:
            counts[point_id] = counts.get(point_id, 0) + 1
    return dict(sorted(counts.items()))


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


def status_signature(status: Any) -> tuple[str, str, str]:
    """插件状态签名（版本 / 路径 / 生命周期状态），用于判断同步是否已完成热更新。"""

    return (
        str(getattr(status, "version", "")),
        str(getattr(status, "path", "")),
        str(getattr(status, "state", "")),
    )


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


# ---------------------------------------------------------------- watcher 配置 / 统计辅助


def watchdog_available() -> bool:
    """可选依赖 watchdog 是否可导入（仅探测，不安装、不联网）。"""

    try:
        importlib.import_module("watchdog.observers")
        importlib.import_module("watchdog.events")
    except Exception:  # noqa: BLE001 可选依赖缺失或损坏一律视为不可用，回退轮询
        return False
    return True


def utc_now() -> str:
    """当前 UTC 时间的 ISO-8601 字符串（健康统计时间戳口径）。"""

    return datetime.now(UTC).isoformat(timespec="milliseconds")


def resolve_jitter_ratio(value: float | None) -> float:
    """解析抖动比例：显式参数优先，其次环境变量，非法环境值回落默认；范围 0~1。"""

    ratio = value
    if ratio is None:
        raw = os.environ.get(WATCH_JITTER_ENV, "").strip()
        if raw:
            try:
                ratio = float(raw)
            except ValueError:
                ratio = DEFAULT_JITTER_RATIO
        else:
            ratio = DEFAULT_JITTER_RATIO
    try:
        resolved = float(ratio)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"jitter_ratio 必须为数字，得到 {value!r}") from exc
    if resolved < 0 or resolved > 1:
        raise ValueError(f"jitter_ratio 必须在 0~1 之间，得到 {resolved!r}")
    return resolved


def new_watch_stats() -> dict[str, Any]:
    """watcher 运行统计的初始快照（JSON 友好；``start_watcher`` 时清零）。"""

    return {
        "interval": None,
        "fallback_interval": None,
        "jitter_ratio": 0.0,
        "driver": "",
        "watch_events": 0,
        "started_at": None,
        "stopped_at": None,
        "last_poll_at": None,
        "last_change_at": None,
        "polls": 0,
        "changes": 0,
        "reloads": 0,
        "syncs": 0,
        "failures": 0,
        "last_error": "",
    }


# ---------------------------------------------------------------- 授权账本读取降级面


_GRANT_LEDGER_LOCK = threading.RLock()
_GRANT_LEDGER_STATE: dict[str, Any] = {
    "active": False,
    "message": "",
    "since": "",
    "failures": 0,
    "failed_at": 0.0,
    "last_success_at": "",
}


def _utc_iso(timestamp: float | None = None) -> str:
    moment = datetime.fromtimestamp(timestamp, UTC) if timestamp is not None else datetime.now(UTC)
    return moment.isoformat(timespec="milliseconds")


def grant_ledger_read_token() -> float:
    """记录一次授权账本读取的开始时刻（用于成功恢复时避免覆盖更晚的失败）."""

    return time.time()


def record_grant_ledger_failure(package_id: str, exc: BaseException) -> None:
    """标记授权账本读取失败（进程内降级状态；仅保留最近错误摘要）."""

    now = time.time()
    detail = f"{type(exc).__name__}: {exc}".strip()[:200]
    with _GRANT_LEDGER_LOCK:
        state = _GRANT_LEDGER_STATE
        state["active"] = True
        state["message"] = f"读取插件授权账本失败（package={package_id or '-'}）：{detail}"
        state["since"] = state["since"] or _utc_iso(now)
        state["failures"] = int(state["failures"]) + 1
        state["failed_at"] = now


def record_grant_ledger_success(token: float) -> None:
    """记录一次授权账本读取成功；仅当没有更晚的失败时恢复非降级状态."""

    now = time.time()
    with _GRANT_LEDGER_LOCK:
        state = _GRANT_LEDGER_STATE
        state["last_success_at"] = _utc_iso(now)
        if state["active"] and float(state.get("failed_at") or 0.0) <= float(token):
            state["active"] = False
            state["message"] = ""
            state["since"] = ""
            state["failures"] = 0


def grant_ledger_health() -> dict[str, Any]:
    """授权账本读取降级状态快照（线程安全、JSON 友好）."""

    with _GRANT_LEDGER_LOCK:
        state = _GRANT_LEDGER_STATE
        return {
            "active": bool(state["active"]),
            "message": str(state["message"]),
            "since": str(state["since"]),
            "failures": int(state["failures"]),
            "last_success_at": str(state["last_success_at"]),
        }


def reset_grant_ledger_health() -> None:
    """重置授权账本降级状态（测试隔离与显式清理用）."""

    with _GRANT_LEDGER_LOCK:
        _GRANT_LEDGER_STATE.update(
            {"active": False, "message": "", "since": "", "failures": 0, "failed_at": 0.0, "last_success_at": ""}
        )


def _stat_entry(path: Path) -> list[int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return [stat.st_mtime_ns, stat.st_size]


def _scan_snapshot_dir(directory: str, prefix: str, files: dict[str, list[int]]) -> None:
    """单层扫描目录并递归子目录（``os.scandir`` 不复跟符号链接，忽略缓存与隐藏垃圾）。"""

    try:
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda item: item.name)
    except OSError:
        return
    for entry in entries:
        if entry.name in _SNAPSHOT_IGNORED_NAMES:
            continue
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in _SNAPSHOT_IGNORED_DIRS:
                    _scan_snapshot_dir(entry.path, f"{prefix}{entry.name}/", files)
                continue
            if not entry.is_file(follow_symlinks=False):
                continue
            if os.path.splitext(entry.name)[1] in _SNAPSHOT_IGNORED_SUFFIXES:
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        files[f"{prefix}{entry.name}"] = [stat.st_mtime_ns, stat.st_size]


def snapshot_files(base: Path) -> dict[str, list[int]]:
    """递归采集目录下文件签名（相对路径 → [mtime_ns, size]）；跳过缓存 / 隐藏垃圾。"""

    files: dict[str, list[int]] = {}
    root = Path(base)
    if not root.is_dir():
        return files
    _scan_snapshot_dir(str(root), "", files)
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
