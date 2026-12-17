#!/usr/bin/env python
"""运行时插件 watcher 大规模浸泡基准（多插件 / 多文件 / 单插件热更新收敛）.

在临时根目录批量生成 inprocess 最小插件（默认 100 插件，每个含 ``xadmin.json`` +
``plugin.py`` + 9 个 JSON 资源文件，约 1100 个文件），启用后启动 ``RuntimePluginHost``
文件轮询 watcher，统计插件规模、polls/changes/reloads/failures、逐次轮询回调耗时、
进程 CPU 占比、内存峰值、线程数、插件模块残留，以及修改单个插件 ``plugin.py`` 后的
热更新收敛耗时。默认自动清理临时目录与 watcher 线程，不触碰工作区数据。

用法::

    python scripts/plugin_runtime_scale_bench.py --json
    python scripts/plugin_runtime_scale_bench.py --plugins 100 --files-per-plugin 9 --duration 20 --interval 0.05 --json

退出码：0 = 全部通过；1 = 存在失败 / 残留线程 / 模块增长 / 清理失败。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from plugin_runtime_watch_soak_common import configure_environment
from plugin_runtime_watch_soak_common import module_count as _module_count
from plugin_runtime_watch_soak_common import peak_memory_mb as _peak_memory_mb
from plugin_runtime_watch_soak_common import record_failure as _record_failure
from plugin_runtime_watch_soak_common import resolve_root as _resolve_root
from plugin_runtime_watch_soak_common import setup_django as _setup_django
from plugin_runtime_watch_soak_common import wait_until as _wait_until
from plugin_runtime_watch_soak_common import watcher_thread_count as _watcher_thread_count

PLUGIN_PREFIX = "scale_plugin_"
HOT_TMP_FILENAME = ".scale-hot.tmp"
STATE_FILENAME = ".runtime-state.json"
STATE_LOCK_FILENAME = ".runtime-state.lock"
SEARCH_POINT = "core.search.provider"
CONFIG_OVERRIDES_ENV = "XADMIN_CONFIG_OVERRIDES"


def plugin_source(package_id: str, value: str) -> str:
    """生成最小插件入口：向 ``core.search.provider`` 注册一条带包名与版本值的贡献。"""

    return (
        "\n".join(
            [
                f"PACKAGE_ID = {package_id!r}",
                f"VALUE = {value!r}",
                "",
                "def register(ctx):",
                "    ctx.register_extension(",
                f"        {SEARCH_POINT!r},",
                "        f'{ctx.package_id}.search',",
                "        lambda query, context=None: [{'value': f'{PACKAGE_ID}:{VALUE}:{query}'}],",
                "        priority=0,",
                "        replace=True,",
                "    )",
                "",
                "def on_enable(ctx):",
                "    pass",
            ]
        )
        + "\n"
    )


def manifest_data(package_id: str, index: int) -> dict[str, Any]:
    """最小运行时插件清单（inprocess 沙箱 + 扩展点 / 服务 / 事件权限）。"""

    return {
        "schemaVersion": 2,
        "id": package_id,
        "name": f"Scale Plugin {index:03d}",
        "version": "1.0.0",
        "kind": "third-party",
        "permissions": ["service.register", "extension.register", "event.subscribe"],
        "sandbox": {"mode": "inprocess", "timeoutMs": 5000, "maxConcurrency": 4},
        "backend": {"apps": []},
    }


def write_plugin_dir(root: Path, index: int, files_per_plugin: int) -> str:
    """写入一个插件的清单 / 入口 / 资源文件，返回插件 id。"""

    package_id = f"{PLUGIN_PREFIX}{index:03d}"
    plugin_dir = root / package_id
    resources = plugin_dir / "resources"
    resources.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "xadmin.json").write_text(
        json.dumps(manifest_data(package_id, index), ensure_ascii=False), encoding="utf-8"
    )
    (plugin_dir / "plugin.py").write_text(plugin_source(package_id, "v0"), encoding="utf-8")
    for item in range(files_per_plugin):
        payload = {"plugin": package_id, "index": item, "kind": "resource"}
        (resources / f"res_{item:02d}.json").write_text(json.dumps(payload), encoding="utf-8")
    return package_id


def write_plugin_version(root: Path, plugin_dir: Path, package_id: str, value: str) -> None:
    """原子替换目标插件的 ``plugin.py``（临时文件放根目录，不触发额外插件变更）。"""

    tmp = root / HOT_TMP_FILENAME
    tmp.write_text(plugin_source(package_id, value), encoding="utf-8")
    os.replace(tmp, plugin_dir / "plugin.py")


def prepare_root(root: Path, args: argparse.Namespace) -> tuple[list[str], list[str], Path]:
    """生成全部插件与状态文件，返回 (全部 id, 启用 id, 热更新目标插件目录)。"""

    from devtools.services.plugin_runtime_store import write_state

    ids = [write_plugin_dir(root, index, args.files_per_plugin) for index in range(args.plugins)]
    enabled = ids if args.enable_plugins <= 0 else ids[: args.enable_plugins]
    write_state(root, enabled)
    return ids, enabled, root / enabled[0]


def search_values(host: Any, query: str = "q") -> list[str]:
    """读取 ``core.search.provider`` 扩展点当前返回值。"""

    report = host.manager.extension_registry.call(SEARCH_POINT, query)
    values: list[str] = []
    for batch in report.results:
        for item in batch:
            if isinstance(item, dict):
                values.append(str(item.get("value", "")))
    return values


def percentile(values: list[float], ratio: float) -> float:
    """最近邻分位数（脚本测量用，空列表返回 0）。"""

    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return round(float(ordered[index]), 3)


def state_counts(host: Any) -> dict[str, int]:
    """按管理器状态统计插件数量（enabled / discovered / failed 等）。"""

    counts: dict[str, int] = {}
    for status in host.manager.status_map().values():
        state = str(getattr(status, "state", "unknown"))
        counts[state] = counts.get(state, 0) + 1
    return counts


def instrumented_host_class() -> type[Any]:
    """构造记录轮询回调耗时的宿主子类（只读观测，不改变宿主行为）。"""

    from devtools.services.plugin_runtime_host import RuntimePluginHost

    class InstrumentedHost(RuntimePluginHost):
        def __init__(self, root: Path) -> None:
            super().__init__(root)
            self.poll_samples_ms: list[float] = []

        def _poll_once(self) -> None:
            started = time.perf_counter()
            try:
                super()._poll_once()
            finally:
                self.poll_samples_ms.append((time.perf_counter() - started) * 1000.0)

    return InstrumentedHost


def _new_stats() -> dict[str, Any]:
    return {
        "plugins": 0,
        "files_per_plugin": 0,
        "files_total": 0,
        "expected_enabled": 0,
        "plugins_available": 0,
        "plugins_enabled": 0,
        "sync_ms": 0.0,
        "snapshot_ms": 0.0,
        "hot_update_plugin": "",
        "hot_update_converged": False,
        "hot_update_convergence_ms": 0.0,
        "reloads_delta": 0,
        "polls": 0,
        "changes": 0,
        "watch_failures": 0,
        "poll_avg_ms": 0.0,
        "poll_max_ms": 0.0,
        "poll_p95_ms": 0.0,
        "cpu_time_s": 0.0,
        "wall_time_s": 0.0,
        "cpu_percent": 0.0,
        "memory_peak_mb": 0.0,
        "module_count_initial": 0,
        "module_count": 0,
        "module_growth": 0,
        "module_peak": 0,
        "watcher_alive": False,
        "watcher_threads": 0,
        "watcher_threads_peak": 0,
        "thread_count": 0,
        "watcher_threads_after_stop": 0,
        "thread_count_after_stop": 0,
        "last_error": "",
        "watch_stats": {},
        "failures": 0,
        "failure_samples": [],
    }


def _sample_peaks(host: Any, stats: dict[str, Any]) -> None:
    stats["module_peak"] = max(int(stats["module_peak"]), _module_count())
    stats["watcher_threads_peak"] = max(int(stats["watcher_threads_peak"]), _watcher_thread_count())


def _expected_value(package_id: str, version: str) -> str:
    return f"{package_id}:{version}:q"


def _converged(host: Any, package_id: str, expected_count: int) -> bool:
    values = search_values(host)
    return (
        len(values) == expected_count
        and _expected_value(package_id, "v1") in values
        and not any(item == _expected_value(package_id, "v0") for item in values)
    )


def _hot_update(
    host: Any,
    root: Path,
    plugin_dir: Path,
    package_id: str,
    expected_count: int,
    timeout: float,
    stats: dict[str, Any],
) -> None:
    before = int(host.watch_stats().get("reloads", 0))
    write_plugin_version(root, plugin_dir, package_id, "v1")
    started = time.monotonic()
    converged = _wait_until(lambda: _converged(host, package_id, expected_count), timeout)
    stats["hot_update_converged"] = converged
    if converged:
        stats["hot_update_convergence_ms"] = round((time.monotonic() - started) * 1000.0, 2)
    else:
        _record_failure(
            stats,
            1,
            f"单插件热更新未收敛：expected={_expected_value(package_id, 'v1')} "
            f"timeout={timeout}s values={len(search_values(host))}",
        )
    stats["reloads_delta"] = max(0, int(host.watch_stats().get("reloads", 0)) - before)


def _drive_window(
    host: Any,
    root: Path,
    plugin_dir: Path,
    enabled_ids: list[str],
    timeout: float,
    args: argparse.Namespace,
    stats: dict[str, Any],
) -> None:
    package_id = enabled_ids[0]
    hot_at = max(0.2, args.duration * 0.4)
    wall_start = time.monotonic()
    cpu_start = time.process_time()
    while time.monotonic() - wall_start < hot_at:
        time.sleep(min(0.05, max(0.005, args.interval)))
        _sample_peaks(host, stats)
    _hot_update(host, root, plugin_dir, package_id, len(enabled_ids), timeout, stats)
    _sample_peaks(host, stats)
    while time.monotonic() - wall_start < args.duration:
        if not host.is_watching():
            _record_failure(stats, 1, "watcher 线程在浸泡期间退出")
            break
        time.sleep(min(0.05, max(0.005, args.interval)))
        _sample_peaks(host, stats)
    wall_elapsed = max(1e-6, time.monotonic() - wall_start)
    cpu_elapsed = max(0.0, time.process_time() - cpu_start)
    stats["wall_time_s"] = round(wall_elapsed, 3)
    stats["cpu_time_s"] = round(cpu_elapsed, 3)
    stats["cpu_percent"] = round(cpu_elapsed / wall_elapsed * 100.0, 2)


def _collect(host: Any, stats: dict[str, Any]) -> None:
    watch_stats = host.watch_stats()
    stats["watch_stats"] = watch_stats
    stats["polls"] = int(watch_stats.get("polls", 0))
    stats["changes"] = int(watch_stats.get("changes", 0))
    stats["last_error"] = str(watch_stats.get("last_error") or "")
    failures = int(watch_stats.get("failures", 0))
    stats["watch_failures"] = failures
    if failures:
        _record_failure(stats, 0, f"watcher failures={failures}: {stats['last_error']}")
    samples = [float(item) for item in getattr(host, "poll_samples_ms", [])]
    stats["poll_avg_ms"] = round(sum(samples) / len(samples), 3) if samples else 0.0
    stats["poll_max_ms"] = round(max(samples), 3) if samples else 0.0
    stats["poll_p95_ms"] = percentile(samples, 0.95)
    stats["plugins_enabled"] = int(state_counts(host).get("enabled", 0))


def _run_bench(root: Path, args: argparse.Namespace, stats: dict[str, Any]) -> None:
    from devtools.services.plugin_runtime_store import snapshot_root

    host_cls = instrumented_host_class()
    ids, enabled_ids, plugin_dir = prepare_root(root, args)
    stats["plugins"] = len(ids)
    stats["files_per_plugin"] = args.files_per_plugin
    stats["files_total"] = sum(1 for path in root.rglob("*") if path.is_file())
    stats["expected_enabled"] = len(enabled_ids)
    stats["hot_update_plugin"] = enabled_ids[0]
    host = host_cls(root)
    timeout = max(2.0, min(30.0, args.interval * 100))
    try:
        started = time.perf_counter()
        summary = host.sync()
        stats["sync_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        stats["plugins_available"] = len(host.manifests)
        stats["plugins_enabled"] = int(state_counts(host).get("enabled", 0))
        if not summary.get("ok"):
            _record_failure(stats, 0, f"初始 sync 未通过：{summary.get('problems')}")
        if len(search_values(host)) != len(enabled_ids):
            _record_failure(stats, 0, f"初始扩展贡献数量异常：{len(search_values(host))} != {len(enabled_ids)}")
        stats["module_count_initial"] = _module_count()
        stats["module_peak"] = stats["module_count_initial"]
        started = time.perf_counter()
        snapshot_root(root)
        stats["snapshot_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        if not host.start_watcher(interval=args.interval, jitter_ratio=0.0):
            _record_failure(stats, 0, "watcher 未启动（start_watcher 返回 False）")
            return
        _drive_window(host, root, plugin_dir, enabled_ids, timeout, args, stats)
    finally:
        _collect(host, stats)
        stats["watcher_alive"] = bool(host.is_watching())
        stats["watcher_threads"] = _watcher_thread_count()
        stats["thread_count"] = threading.active_count()
        stats["module_count"] = _module_count()
        stats["module_growth"] = int(stats["module_count"]) - int(stats["module_count_initial"])
        stats["memory_peak_mb"] = _peak_memory_mb()
        host.stop_watcher()
        stats["watcher_threads_after_stop"] = _watcher_thread_count()
        stats["thread_count_after_stop"] = threading.active_count()
    if not stats["watcher_alive"]:
        _record_failure(stats, 1, "watcher 在浸泡结束时未保持存活")


def _cleanup(root: Path, remove_root: bool) -> bool:
    try:
        if remove_root:
            shutil.rmtree(root)
        else:
            for entry in root.iterdir():
                if entry.is_dir() and entry.name.startswith(PLUGIN_PREFIX):
                    shutil.rmtree(entry)
            for name in (STATE_FILENAME, STATE_LOCK_FILENAME, HOT_TMP_FILENAME):
                path = root / name
                if path.exists():
                    path.unlink()
    except OSError:
        return False
    return True


def _is_ok(result: dict[str, Any]) -> bool:
    if int(result.get("failures", 0)) > 0:
        return False
    if int(result.get("plugins_available", 0)) != int(result.get("plugins", 0)):
        return False
    expected = int(result.get("expected_enabled", 0))
    if expected <= 0 or int(result.get("plugins_enabled", 0)) != expected:
        return False
    if int(result.get("polls", 0)) <= 0:
        return False
    if not result.get("hot_update_converged"):
        return False
    if not result.get("watcher_alive"):
        return False
    if int(result.get("module_count", 0)) != expected or int(result.get("module_growth", 0)) != 0:
        return False
    if int(result.get("watcher_threads_after_stop", 0)) != 0:
        return False
    return bool(result.get("cleanup"))


def _emit(result: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(
        "plugin runtime scale bench: "
        f"ok={result['ok']} plugins={result['plugins']} available={result['plugins_available']} "
        f"enabled={result['plugins_enabled']} files={result['files_total']} "
        f"polls={result['polls']} changes={result['changes']} reloads_delta={result['reloads_delta']} "
        f"failures={result['failures']} elapsed={result['elapsed']}s "
        f"sync_ms={result['sync_ms']} snapshot_ms={result['snapshot_ms']} "
        f"poll_avg_ms={result['poll_avg_ms']} poll_p95_ms={result['poll_p95_ms']} poll_max_ms={result['poll_max_ms']} "
        f"cpu={result['cpu_percent']}% peak_mb={result['memory_peak_mb']} "
        f"hot_update_ms={result['hot_update_convergence_ms']} converged={result['hot_update_converged']} "
        f"modules={result['module_count']} (growth={result['module_growth']}) "
        f"watcher_alive={result['watcher_alive']} cleanup={result['cleanup']}"
    )
    for sample in result.get("failure_samples") or []:
        print(f"  - {sample}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="运行时插件 watcher 大规模浸泡基准（多插件 / 多文件 / 热更新收敛）")
    parser.add_argument("--dir", default="", help="运行时根目录（默认自动创建临时目录并在结束后清理）")
    parser.add_argument("--plugins", type=int, default=100, help="生成的 inprocess 插件数（默认 100）")
    parser.add_argument("--files-per-plugin", type=int, default=9, help="每个插件的 JSON 资源文件数（默认 9）")
    parser.add_argument("--enable-plugins", type=int, default=0, help="启用插件数（默认 0 表示全部启用）")
    parser.add_argument("--duration", type=float, default=20.0, help="浸泡时长秒（默认 20）")
    parser.add_argument("--interval", type=float, default=0.05, help="watcher 轮询间隔秒（默认 0.05）")
    parser.add_argument("--json", action="store_true", help="仅向 stdout 输出 JSON 结果")
    return parser


def _parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.plugins < 1:
        parser.error("--plugins 必须 ≥ 1")
    if args.files_per_plugin < 0:
        parser.error("--files-per-plugin 不能为负数")
    if args.enable_plugins < 0 or args.enable_plugins > args.plugins:
        parser.error("--enable-plugins 必须在 0 与 --plugins 之间")
    if args.duration <= 0:
        parser.error("--duration 必须为正数")
    if args.interval <= 0:
        parser.error("--interval 必须为正数")
    return parser, args


def _isolate_environment() -> None:
    """固定基准进程环境：CLI 角色、隔离 DB / 日志、跳过启动期后台探测.

    ``PYTEST_XDIST_WORKER`` 置空只为命中 common 启动钩子的跳过分支，避免后台
    ``django_ready`` 线程探测外部 DB / Redis 干扰基准与污染输出；脚本自行托管宿主。
    """

    os.environ["XADMIN_PROCESS_ROLE"] = "cli"
    os.environ.setdefault("PYTEST_XDIST_WORKER", "")
    merged: dict[str, Any] = {}
    raw = os.environ.get(CONFIG_OVERRIDES_ENV, "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            merged.update(parsed)
    merged.setdefault("DB_ENGINE", "sqlite3")
    merged.setdefault("DB_DATABASE", ":memory:")
    merged.setdefault("LOG_LEVEL", "CRITICAL")
    os.environ[CONFIG_OVERRIDES_ENV] = json.dumps(merged, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    parser, args = _parse_args(argv)
    started = time.monotonic()
    try:
        root, remove_root = _resolve_root(args.dir)
    except ValueError as exc:
        parser.error(str(exc))
    result: dict[str, Any] = {"ok": False, "root": str(root), "duration": args.duration, "cleanup": False}
    result["interval"] = args.interval
    result.update(_new_stats())
    try:
        _isolate_environment()
        configure_environment(root)
        _setup_django()
        _run_bench(root, args, result)
    except Exception as exc:  # noqa: BLE001 脚本顶层边界：统一收敛为失败结果与退出码
        _record_failure(result, 0, f"fatal: {type(exc).__name__}: {exc}")
    finally:
        result["cleanup"] = _cleanup(root, remove_root)
    result["elapsed"] = round(time.monotonic() - started, 3)
    result["ok"] = _is_ok(result)
    _emit(result, args.json)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
