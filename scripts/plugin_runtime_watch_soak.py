#!/usr/bin/env python
"""运行时插件 watcher 浸泡验证脚本（长期驻留 / 模块泄漏 / 线程稳定 / 多进程共享根）.

在临时目录创建最小运行时插件，启动 ``RuntimePluginHost`` 的文件轮询 watcher，
循环执行「热更新 plugin.py → 状态文件停用 / 启用 → 定期手动 reload」并逐轮校验
extension 值与插件状态，汇总耗时、轮次、重载次数、残留 generation 模块数、
watcher 线程数与内存峰值。

- 默认单进程（``--workers 1``）：驱动与 watcher 在同一进程；
- 多进程（``--workers N``，N > 1）：派生 N 个独立 Python 子进程各自运行
  ``RuntimePluginHost`` watcher 共享同一运行时根与状态文件，主进程只负责驱动
  插件更新 / 状态切换并汇总各子进程最差指标与失败数。
  每个子进程运行前需能独立导入项目依赖（脚本会自行补 ``sys.path``）。

默认自动创建并清理临时目录与全部子进程，不触碰工作区数据。

用法::

    python scripts/plugin_runtime_watch_soak.py --duration 60 --interval 0.05 --json
    python scripts/plugin_runtime_watch_soak.py --cycles 100 --interval 0.02 --dir /tmp/soak
    python scripts/plugin_runtime_watch_soak.py --workers 3 --duration 60 --interval 0.05 --json

退出码：0 = 全部通过；1 = 存在失败 / 残留线程 / 模块泄漏 / 清理失败。
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path
from typing import Any

from plugin_runtime_watch_soak_common import PLUGIN_ID
from plugin_runtime_watch_soak_common import cleanup_root as _cleanup_root
from plugin_runtime_watch_soak_common import configure_environment as _configure_environment
from plugin_runtime_watch_soak_common import module_count as _module_count
from plugin_runtime_watch_soak_common import peak_memory_mb as _peak_memory_mb
from plugin_runtime_watch_soak_common import prepare_root as _prepare_root
from plugin_runtime_watch_soak_common import record_failure as _record_failure
from plugin_runtime_watch_soak_common import resolve_root as _resolve_root
from plugin_runtime_watch_soak_common import search_values as _search_values
from plugin_runtime_watch_soak_common import setup_django as _setup_django
from plugin_runtime_watch_soak_common import wait_until as _wait_until
from plugin_runtime_watch_soak_common import wait_value as _wait_value
from plugin_runtime_watch_soak_common import watcher_thread_count as _watcher_thread_count
from plugin_runtime_watch_soak_common import write_plugin_source as _write_plugin_source
from plugin_runtime_watch_soak_mp import run_multiprocess, run_worker, write_worker_fatal

__all__ = ["build_parser", "main"]


def _state_is(host: Any, state: str) -> bool:
    status = host.manager.get(PLUGIN_ID)
    return status is not None and str(status.state) == state


def _generation_reloaded(host: Any, version: str, restarts_before: int) -> bool:
    status = host.manager.get(PLUGIN_ID)
    return (
        status is not None
        and str(status.state) == "enabled"
        and int(status.restart_count) > restarts_before
        and _search_values(host) == [f"{version}:q"]
    )


def _run_generation_cycle(
    host: Any,
    root: Path,
    plugin_dir: Path,
    cycle: int,
    timeout: float,
    stats: dict[str, Any],
) -> bool:
    version = f"v{cycle}"
    before = host.manager.get(PLUGIN_ID)
    restarts_before = int(before.restart_count) if before is not None else 0
    _write_plugin_source(root, plugin_dir, version)
    if not _wait_until(lambda: _generation_reloaded(host, version, restarts_before), timeout):
        status = host.manager.get(PLUGIN_ID)
        _record_failure(
            stats,
            cycle,
            f"热更新未生效：expected={version} actual={_search_values(host)} "
            f"state={getattr(status, 'state', None)} "
            f"restart_count={getattr(status, 'restart_count', None)} expected_after={restarts_before}",
        )
        return False
    after = host.manager.get(PLUGIN_ID)
    if after is None or str(after.state) != "enabled":
        _record_failure(stats, cycle, f"热更新后状态异常：{getattr(after, 'state', None)}")
        return False
    reloaded = max(0, int(after.restart_count) - restarts_before)
    if reloaded == 0:
        _record_failure(stats, cycle, f"热更新未完成：expected={version} restart_count 未增长")
        return False
    stats["reloads"] = int(stats["reloads"]) + reloaded
    return True


def _run_state_toggle(host: Any, root: Path, version: str, cycle: int, timeout: float, stats: dict[str, Any]) -> None:
    from devtools.services.plugin_runtime_store import write_state

    write_state(root, [])
    if not _wait_until(lambda: _state_is(host, "discovered"), timeout) or _search_values(host):
        _record_failure(stats, cycle, "状态文件停用未生效（期望 discovered 且贡献已撤销）")
        return
    write_state(root, [PLUGIN_ID])
    if not _wait_until(lambda: _state_is(host, "enabled") and _search_values(host) == [f"{version}:q"], timeout):
        _record_failure(stats, cycle, "状态文件重新启用未生效")
        return
    stats["state_toggles"] = int(stats["state_toggles"]) + 1


def _run_manual_reload(host: Any, version: str, cycle: int, stats: dict[str, Any]) -> None:
    result = host.reload(PLUGIN_ID)
    if not result.get("ok") or _search_values(host) != [f"{version}:q"]:
        _record_failure(stats, cycle, f"手动 reload 失败：{result.get('error') or result.get('problems')}")
        return
    stats["manual_reloads"] = int(stats["manual_reloads"]) + 1


def _sample_peaks(host: Any, stats: dict[str, Any]) -> None:
    stats["module_peak"] = max(int(stats["module_peak"]), _module_count())
    stats["watcher_threads_peak"] = max(int(stats["watcher_threads_peak"]), _watcher_thread_count())


def _soak_loop(
    host: Any,
    root: Path,
    plugin_dir: Path,
    args: argparse.Namespace,
    timeout: float,
    stats: dict[str, Any],
) -> None:
    started = time.monotonic()
    cycle = 0
    while True:
        if args.cycles > 0 and cycle >= args.cycles:
            break
        if args.duration > 0 and cycle > 0 and time.monotonic() - started >= args.duration:
            break
        cycle += 1
        if not _run_generation_cycle(host, root, plugin_dir, cycle, timeout, stats):
            if not host.is_watching():
                _record_failure(stats, cycle, "watcher 在热更新失败后已退出")
                break
            _sample_peaks(host, stats)
            continue
        version = f"v{cycle}"
        if cycle % 5 == 0:
            _run_state_toggle(host, root, version, cycle, timeout, stats)
        if cycle % 7 == 0:
            _run_manual_reload(host, version, cycle, stats)
        if not host.is_watching():
            _record_failure(stats, cycle, "watcher 线程已退出")
            break
        _sample_peaks(host, stats)
        stats["cycles"] = cycle
    stats["cycles"] = cycle
    stats["loop_elapsed"] = round(time.monotonic() - started, 3)


def _new_stats() -> dict[str, Any]:
    return {
        "cycles": 0,
        "reloads": 0,
        "state_toggles": 0,
        "manual_reloads": 0,
        "failures": 0,
        "failure_samples": [],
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
        "memory_peak_mb": 0.0,
        "loop_elapsed": 0.0,
        "polls": 0,
        "changes": 0,
        "syncs": 0,
        "last_error": "",
        "watch_stats": {},
        "workers": 1,
        "worker_results": [],
    }


def _merge_watch_stats(host: Any, stats: dict[str, Any]) -> None:
    watch_stats = host.watch_stats()
    stats["watch_stats"] = watch_stats
    stats["polls"] = int(watch_stats.get("polls", 0))
    stats["changes"] = int(watch_stats.get("changes", 0))
    stats["syncs"] = int(watch_stats.get("syncs", 0))
    stats["last_error"] = str(watch_stats.get("last_error") or "")
    watcher_failures = int(watch_stats.get("failures", 0))
    if watcher_failures:
        stats["failures"] = int(stats["failures"]) + watcher_failures
        samples: list[str] = stats["failure_samples"]
        if len(samples) < 10:
            samples.append(f"watcher failures={watcher_failures}: {stats['last_error']}")


def _soak(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    from devtools.services.plugin_runtime_host import RuntimePluginHost

    stats = _new_stats()
    plugin_dir = _prepare_root(root)
    host = RuntimePluginHost(root)
    timeout = max(1.0, args.interval * 40)
    try:
        summary = host.sync()
        if not summary.get("ok"):
            _record_failure(stats, 0, f"初始 sync 未通过：{summary.get('problems')}")
        if not _wait_value(host, "v0", timeout):
            _record_failure(stats, 0, f"初始插件未生效：{_search_values(host)}")
        stats["module_count_initial"] = _module_count()
        stats["module_peak"] = stats["module_count_initial"]
        if host.start_watcher(interval=args.interval):
            _soak_loop(host, root, plugin_dir, args, timeout, stats)
        else:
            _record_failure(stats, 0, "watcher 未启动（start_watcher 返回 False）")
    finally:
        _merge_watch_stats(host, stats)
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
        _record_failure(stats, int(stats["cycles"]), "watcher 在浸泡结束时未保持存活")
    return stats


def _empty_result(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "root": str(root),
        "duration": args.duration,
        "interval": args.interval,
        "cycles_limit": args.cycles,
        "cleanup": False,
        "workers": args.workers,
    }
    result.update(_new_stats())
    result["workers"] = args.workers
    return result


def _is_ok(result: dict[str, Any]) -> bool:
    if int(result.get("failures", 0)) > 0:
        return False
    if int(result.get("cycles", 0)) <= 0:
        return False
    if not result.get("watcher_alive"):
        return False
    if int(result.get("module_count", 0)) != 1 or int(result.get("module_growth", 0)) != 0:
        return False
    if int(result.get("watcher_threads_after_stop", 0)) != 0:
        return False
    return bool(result.get("cleanup"))


def _emit(result: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(
        "plugin runtime watcher soak: "
        f"ok={result['ok']} cycles={result['cycles']} reloads={result['reloads']} "
        f"polls={result.get('polls', 0)} changes={result.get('changes', 0)} "
        f"workers={result.get('workers', 1)} failures={result['failures']} elapsed={result['elapsed']}s "
        f"modules={result['module_count']} (growth={result['module_growth']}) "
        f"watcher_alive={result['watcher_alive']} peak_mb={result['memory_peak_mb']}"
    )
    for sample in result.get("failure_samples") or []:
        print(f"  - {sample}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="运行时插件 watcher 浸泡验证（临时目录 + 轮询热更新）")
    parser.add_argument("--dir", default="", help="运行时根目录（默认自动创建临时目录并在结束后清理）")
    parser.add_argument("--duration", type=float, default=30.0, help="浸泡时长秒（默认 30；与 --cycles 先到先停）")
    parser.add_argument("--interval", type=float, default=0.05, help="watcher 轮询间隔秒（默认 0.05）")
    parser.add_argument("--cycles", type=int, default=0, help="最大轮次（默认 0 表示不限，仅受 --duration 约束）")
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="独立 watcher 子进程数（默认 1 单进程；>1 时多进程共享同一 root，主进程只驱动更新）",
    )
    parser.add_argument("--json", action="store_true", help="仅向 stdout 输出 JSON 结果")
    parser.add_argument("--tracemalloc", action="store_true", help="附加 tracemalloc 内存峰值统计（有开销）")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--control-dir", default="", help=argparse.SUPPRESS)
    parser.add_argument("--worker-id", type=int, default=-1, help=argparse.SUPPRESS)
    return parser


def _parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.interval <= 0:
        parser.error("--interval 必须为正数")
    if args.duration < 0 or args.cycles < 0:
        parser.error("--duration / --cycles 不能为负数")
    if args.duration == 0 and args.cycles == 0 and not args.worker:
        parser.error("--duration 与 --cycles 不能同时为 0")
    if not args.worker:
        if args.workers < 1:
            parser.error("--workers 必须 ≥ 1")
        if args.workers > 16:
            parser.error("--workers 上限为 16")
    return parser, args


def _run_worker_main(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if not args.dir or not args.control_dir or args.worker_id < 0:
        parser.error("--worker 需要 --dir / --control-dir / --worker-id")
    root = Path(args.dir).expanduser().resolve()
    try:
        _configure_environment(root)
        _setup_django()
    except Exception as exc:  # noqa: BLE001 子进程启动边界：落结果文件供父进程诊断
        write_worker_fatal(Path(args.control_dir), args.worker_id, exc)
        return 1
    return run_worker(root, args)


def main(argv: list[str] | None = None) -> int:
    parser, args = _parse_args(argv)
    if args.worker:
        return _run_worker_main(parser, args)
    started = time.monotonic()
    try:
        root, remove_root = _resolve_root(args.dir)
    except ValueError as exc:
        parser.error(str(exc))
    result = _empty_result(root, args)
    try:
        _configure_environment(root)
        _setup_django()
        if args.tracemalloc:
            import tracemalloc

            tracemalloc.start()
        if args.workers > 1:
            run_multiprocess(root, args, result)
        else:
            result.update(_soak(root, args))
    except Exception as exc:  # noqa: BLE001 脚本顶层边界：统一收敛为失败结果与退出码
        stats = result
        stats["failures"] = int(stats["failures"]) + 1
        samples: list[str] = stats["failure_samples"]
        samples.append(f"fatal: {type(exc).__name__}: {exc}")
    finally:
        result["cleanup"] = _cleanup_root(root, remove_root)
        if args.tracemalloc:
            import tracemalloc

            if tracemalloc.is_tracing():
                current, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                result["tracemalloc_current_mb"] = round(current / (1024 * 1024), 3)
                result["tracemalloc_peak_mb"] = round(peak / (1024 * 1024), 3)
    result["elapsed"] = round(time.monotonic() - started, 3)
    result["ok"] = _is_ok(result)
    _emit(result, args.json)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
