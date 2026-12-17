#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""运行时插件 watcher 多进程浸泡：独立子进程入口与主进程编排.

子进程（``--worker``）各自创建 :class:`RuntimePluginHost` 与文件轮询 watcher，
共享同一运行时根与状态文件；主进程只负责驱动插件更新 / 状态切换并在结束时写入
预期版本 + 停止信号，汇总各子进程最差指标与失败数。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from plugin_runtime_watch_soak_common import (
    PLUGIN_ID,
    module_count,
    peak_memory_mb,
    prepare_root,
    record_failure,
    search_values,
    wait_until,
    wait_value,
    watcher_thread_count,
    write_plugin_source,
)

#: 子进程收敛预期等待下限（秒；按 interval 放大）
_MIN_CONVERGE_TIMEOUT = 8.0
#: 失败样本上限
_MAX_SAMPLES = 10


def _worker_stats() -> dict[str, Any]:
    return {
        "ok": False,
        "pid": os.getpid(),
        "converged": False,
        "final_values": [],
        "final_state": "",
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
        "elapsed": 0.0,
        "polls": 0,
        "changes": 0,
        "reloads": 0,
        "syncs": 0,
        "last_error": "",
        "watch_stats": {},
    }


def _worker_failure(stats: dict[str, Any], reason: str) -> None:
    stats["failures"] = int(stats["failures"]) + 1
    samples: list[str] = stats["failure_samples"]
    if len(samples) < _MAX_SAMPLES:
        samples.append(reason)


def write_worker_fatal(control: Path, worker_id: int, exc: BaseException) -> None:
    """子进程启动失败时写出最小结果文件，供父进程汇总诊断。"""

    stats = _worker_stats()
    _worker_failure(stats, f"fatal: {type(exc).__name__}: {exc}")
    try:
        (control / f"result-{worker_id}.json").write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _worker_converged(host: Any, version: str, enabled: bool) -> bool:
    status = host.manager.get(PLUGIN_ID)
    if status is None:
        return False
    if enabled:
        return str(status.state) == "enabled" and search_values(host) == [f"{version}:q"]
    return str(status.state) != "enabled" and not search_values(host)


def _merge_host_stats(host: Any, stats: dict[str, Any]) -> None:
    watch_stats = host.watch_stats()
    stats["watch_stats"] = watch_stats
    stats["polls"] = int(watch_stats.get("polls", 0))
    stats["changes"] = int(watch_stats.get("changes", 0))
    stats["reloads"] = int(watch_stats.get("reloads", 0))
    stats["syncs"] = int(watch_stats.get("syncs", 0))
    stats["last_error"] = str(watch_stats.get("last_error") or "")
    host_failures = int(watch_stats.get("failures", 0))
    if host_failures:
        stats["failures"] = int(stats["failures"]) + host_failures
        if len(stats["failure_samples"]) < _MAX_SAMPLES:
            stats["failure_samples"].append(f"watcher failures={host_failures}: {stats['last_error']}")


def _worker_ok(stats: dict[str, Any]) -> bool:
    if int(stats.get("failures", 0)) > 0:
        return False
    if not stats.get("converged"):
        return False
    if not stats.get("watcher_alive"):
        return False
    if int(stats.get("module_count", 0)) != 1 or int(stats.get("module_growth", 0)) != 0:
        return False
    if int(stats.get("watcher_threads_after_stop", 0)) != 0:
        return False
    return True


def _sample_worker_peaks(stats: dict[str, Any]) -> None:
    stats["module_peak"] = max(int(stats["module_peak"]), module_count())
    stats["watcher_threads_peak"] = max(int(stats["watcher_threads_peak"]), watcher_thread_count())


def _wait_for_stop(stop_file: Path, stats: dict[str, Any]) -> None:
    while not stop_file.exists():
        _sample_worker_peaks(stats)
        time.sleep(0.02)


def _finish_worker(host: Any, stats: dict[str, Any]) -> None:
    if host is not None:
        _merge_host_stats(host, stats)
        stats["watcher_alive"] = bool(host.is_watching())
        stats["watcher_threads"] = watcher_thread_count()
        stats["thread_count"] = threading.active_count()
        try:
            host.stop_watcher()
        except Exception as exc:  # noqa: BLE001 停止 watcher 失败记录后继续写结果
            _worker_failure(stats, f"stop_watcher 失败：{exc}")
    if not stats["watcher_alive"]:
        _worker_failure(stats, "watcher 在浸泡结束时未保持存活")
    stats["watcher_threads_after_stop"] = watcher_thread_count()
    stats["thread_count_after_stop"] = threading.active_count()
    stats["module_count"] = module_count()
    stats["module_growth"] = int(stats["module_count"]) - int(stats["module_count_initial"])
    stats["module_peak"] = max(int(stats["module_peak"]), int(stats["module_count"]))
    if int(stats["module_count"]) != 1 or int(stats["module_growth"]) != 0:
        _worker_failure(
            stats,
            f"模块泄漏：count={stats['module_count']} growth={stats['module_growth']}",
        )
    if int(stats["watcher_threads_after_stop"]) != 0:
        _worker_failure(stats, f"停止后残留 watcher 线程：{stats['watcher_threads_after_stop']}")
    stats["memory_peak_mb"] = peak_memory_mb()
    stats["ok"] = _worker_ok(stats)


def run_worker(root: Path, args: argparse.Namespace) -> int:
    """子进程入口：独立 watcher 运行至停止信号，收敛到预期后回收线程并写结果 JSON。"""

    from devtools.services.plugin_runtime_host import RuntimePluginHost

    control = Path(args.control_dir)
    worker_id = int(args.worker_id)
    ready_file = control / f"ready-{worker_id}"
    stop_file = control / "stop"
    expect_file = control / "expect.json"
    result_file = control / f"result-{worker_id}.json"
    stats = _worker_stats()
    started = time.monotonic()
    host: Any = None
    write_ok = True
    try:
        host = RuntimePluginHost(root)
        summary = host.sync()
        if not summary.get("ok"):
            _worker_failure(stats, f"初始 sync 未通过：{summary.get('problems')}")
        timeout = max(2.0, float(args.interval) * 40)
        if not wait_value(host, "v0", timeout):
            _worker_failure(stats, f"初始插件未生效：{search_values(host)}")
        stats["module_count_initial"] = module_count()
        stats["module_peak"] = stats["module_count_initial"]
        if not host.start_watcher(interval=args.interval, jitter_ratio=0.0):
            _worker_failure(stats, "watcher 未启动（start_watcher 返回 False）")
        ready_file.write_text(str(os.getpid()), encoding="utf-8")
        _wait_for_stop(stop_file, stats)
        expected: dict[str, Any] = {}
        try:
            expected = json.loads(expect_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            _worker_failure(stats, f"读取预期文件失败：{exc}")
        version = str(expected.get("version") or "")
        enabled = bool(expected.get("enabled", True))
        converge_timeout = max(_MIN_CONVERGE_TIMEOUT, float(args.interval) * 20)
        converged = bool(version) and wait_until(lambda: _worker_converged(host, version, enabled), converge_timeout)
        stats["converged"] = converged
        if not converged:
            _worker_failure(stats, f"未收敛到预期：expected={version}:{enabled} actual={search_values(host)}")
        status = host.manager.get(PLUGIN_ID)
        stats["final_values"] = search_values(host)
        stats["final_state"] = str(status.state) if status is not None else "missing"
    except Exception as exc:  # noqa: BLE001 子进程顶层边界：写入失败结果供父进程汇总
        _worker_failure(stats, f"fatal: {type(exc).__name__}: {exc}")
    finally:
        _finish_worker(host, stats)
        stats["elapsed"] = round(time.monotonic() - started, 3)
        try:
            result_file.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            print(f"worker {worker_id} 写结果失败：{exc}", file=sys.stderr)
            write_ok = False
    return 0 if (write_ok and stats["ok"]) else 1


# ------------------------------------------------------------ 主进程编排


def _spawn_workers(
    root: Path,
    args: argparse.Namespace,
    control_dir: Path,
) -> tuple[list[subprocess.Popen[str]], list[Any]]:
    """派生子进程：日志写文件而非管道，避免父进程不读取时管道写满阻塞 watcher。"""

    script = Path(__file__).resolve().with_name("plugin_runtime_watch_soak.py")
    procs: list[subprocess.Popen[str]] = []
    handles: list[Any] = []
    for worker_id in range(args.workers):
        cmd = [
            sys.executable,
            str(script),
            "--worker",
            "--dir",
            str(root),
            "--interval",
            str(args.interval),
            "--control-dir",
            str(control_dir),
            "--worker-id",
            str(worker_id),
        ]
        log_path = control_dir / f"worker-{worker_id}.log"
        handle = log_path.open("w", encoding="utf-8")
        handles.append(handle)
        procs.append(
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=handle,
                text=True,
            )
        )
    return procs, handles


def _wait_workers_ready(
    procs: list[subprocess.Popen[str]],
    control_dir: Path,
    timeout: float,
    stats: dict[str, Any],
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        exited = [index for index, proc in enumerate(procs) if proc.poll() is not None]
        if exited:
            for index in exited:
                record_failure(stats, 0, f"worker {index} 提前退出（code={procs[index].returncode}）")
            return False
        if all((control_dir / f"ready-{index}").exists() for index in range(len(procs))):
            return True
        time.sleep(0.02)
    record_failure(stats, 0, f"等待 watcher 子进程就绪超时（{timeout}s）")
    return False


def _drive_cycles(root: Path, plugin_dir: Path, args: argparse.Namespace, stats: dict[str, Any]) -> None:
    from devtools.services.plugin_runtime_store import write_state

    started = time.monotonic()
    cycle = 0
    while True:
        if args.cycles > 0 and cycle >= args.cycles:
            break
        if args.duration > 0 and cycle > 0 and time.monotonic() - started >= args.duration:
            break
        cycle += 1
        write_plugin_source(root, plugin_dir, f"v{cycle}")
        stats["cycles"] = cycle
        if cycle % 5 == 0:
            write_state(root, [])
            time.sleep(min(0.2, max(0.02, args.interval * 3)))
            write_state(root, [PLUGIN_ID])
            stats["state_toggles"] = int(stats["state_toggles"]) + 1
        time.sleep(min(0.25, max(0.005, args.interval * 0.5)))
    stats["loop_elapsed"] = round(time.monotonic() - started, 3)


def _signal_stop(root: Path, plugin_dir: Path, control_dir: Path, stats: dict[str, Any]) -> None:
    from devtools.services.plugin_runtime_store import write_state

    cycle = int(stats["cycles"])
    version = f"v{cycle}" if cycle > 0 else "v0"
    write_plugin_source(root, plugin_dir, version)
    write_state(root, [PLUGIN_ID])
    expect = {"version": version, "enabled": True}
    (control_dir / "expect.json").write_text(json.dumps(expect, ensure_ascii=False), encoding="utf-8")
    (control_dir / "stop").write_text(version, encoding="utf-8")


def _collect_worker_results(
    procs: list[subprocess.Popen[str]],
    control_dir: Path,
    args: argparse.Namespace,
    stats: dict[str, Any],
) -> list[dict[str, Any]]:
    timeout = max(15.0, float(args.interval) * 20 + 5.0)
    results: list[dict[str, Any]] = []
    for worker_id, proc in enumerate(procs):
        if proc.poll() is None:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
                record_failure(stats, int(stats["cycles"]), f"worker {worker_id} 收敛/退出超时（已终止）")
        result_file = control_dir / f"result-{worker_id}.json"
        if not result_file.exists():
            record_failure(stats, int(stats["cycles"]), f"worker {worker_id} 未写出结果（code={proc.returncode}）")
            continue
        try:
            data = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            record_failure(stats, int(stats["cycles"]), f"worker {worker_id} 结果不可解析：{exc}")
            continue
        if not isinstance(data, dict):
            record_failure(stats, int(stats["cycles"]), f"worker {worker_id} 结果形状非法")
            continue
        data["worker_id"] = worker_id
        if proc.returncode not in (0, None) and data.get("ok"):
            record_failure(stats, int(stats["cycles"]), f"worker {worker_id} 退出码异常：{proc.returncode}")
        if proc.returncode not in (0, None) or not data.get("ok"):
            log_path = control_dir / f"worker-{worker_id}.log"
            try:
                tail = log_path.read_text(encoding="utf-8").strip()[-400:]
            except OSError:
                tail = ""
            if tail:
                data["stderr_tail"] = tail
        results.append(data)
    return results


def _apply_aggregate(stats: dict[str, Any], results: list[dict[str, Any]], worker_count: int) -> None:
    stats["workers"] = worker_count
    stats["worker_results"] = results
    if not results:
        record_failure(stats, int(stats.get("cycles", 0)), "无任何 worker 结果可汇总")
        return
    worker_failures = sum(int(item.get("failures", 0) or 0) for item in results)
    samples: list[str] = stats["failure_samples"]
    for index, item in enumerate(results):
        for sample in item.get("failure_samples") or []:
            if len(samples) < _MAX_SAMPLES:
                samples.append(f"worker-{item.get('worker_id', index)}: {sample}")
    stats["failures"] = int(stats["failures"]) + worker_failures
    stats["polls"] = sum(int(item.get("polls", 0) or 0) for item in results)
    stats["changes"] = sum(int(item.get("changes", 0) or 0) for item in results)
    stats["reloads"] = sum(int(item.get("reloads", 0) or 0) for item in results)
    stats["syncs"] = sum(int(item.get("syncs", 0) or 0) for item in results)
    stats["module_count_initial"] = max(int(item.get("module_count_initial", 0) or 0) for item in results)
    stats["module_count"] = max(int(item.get("module_count", 0) or 0) for item in results)
    stats["module_growth"] = max(int(item.get("module_growth", 0) or 0) for item in results)
    stats["module_peak"] = max(int(item.get("module_peak", 0) or 0) for item in results)
    stats["watcher_alive"] = len(results) == worker_count and all(bool(item.get("watcher_alive")) for item in results)
    stats["watcher_threads"] = max(int(item.get("watcher_threads", 0) or 0) for item in results)
    stats["watcher_threads_peak"] = max(int(item.get("watcher_threads_peak", 0) or 0) for item in results)
    stats["thread_count"] = max(int(item.get("thread_count", 0) or 0) for item in results)
    stats["watcher_threads_after_stop"] = max(int(item.get("watcher_threads_after_stop", 0) or 0) for item in results)
    stats["thread_count_after_stop"] = max(int(item.get("thread_count_after_stop", 0) or 0) for item in results)
    stats["memory_peak_mb"] = max(float(item.get("memory_peak_mb", 0.0) or 0.0) for item in results)
    stats["last_error"] = next((str(item.get("last_error") or "") for item in results if item.get("last_error")), "")
    stats["worker_summary"] = {
        "min_polls": min(int(item.get("polls", 0) or 0) for item in results),
        "max_polls": max(int(item.get("polls", 0) or 0) for item in results),
        "min_changes": min(int(item.get("changes", 0) or 0) for item in results),
        "max_changes": max(int(item.get("changes", 0) or 0) for item in results),
        "min_reloads": min(int(item.get("reloads", 0) or 0) for item in results),
        "max_reloads": max(int(item.get("reloads", 0) or 0) for item in results),
        "min_syncs": min(int(item.get("syncs", 0) or 0) for item in results),
        "max_syncs": max(int(item.get("syncs", 0) or 0) for item in results),
        "max_peak_mb": stats["memory_peak_mb"],
        "last_errors": [str(item.get("last_error")) for item in results if item.get("last_error")],
    }


def run_multiprocess(root: Path, args: argparse.Namespace, stats: dict[str, Any]) -> dict[str, Any]:
    """主进程编排：派生多个独立 watcher 子进程，驱动共享根变更并汇总最差指标。"""

    plugin_dir = prepare_root(root)
    control_dir = Path(tempfile.mkdtemp(prefix="xadmin-plugin-soak-ctl-"))
    procs: list[subprocess.Popen[str]] = []
    handles: list[Any] = []
    try:
        procs, handles = _spawn_workers(root, args, control_dir)
        ready_timeout = max(20.0, float(args.interval) * 20 + 10.0)
        ready = _wait_workers_ready(procs, control_dir, ready_timeout, stats)
        results: list[dict[str, Any]] = []
        if ready:
            _drive_cycles(root, plugin_dir, args, stats)
            _signal_stop(root, plugin_dir, control_dir, stats)
            results = _collect_worker_results(procs, control_dir, args, stats)
        _apply_aggregate(stats, results, args.workers)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    pass
        for handle in handles:
            try:
                handle.close()
            except OSError:
                pass
        shutil.rmtree(control_dir, ignore_errors=True)
    return stats
