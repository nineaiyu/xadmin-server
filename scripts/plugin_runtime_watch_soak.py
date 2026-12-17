#!/usr/bin/env python
"""运行时插件 watcher 浸泡验证脚本（长期驻留 / 模块泄漏 / 线程稳定）.

在临时目录创建最小运行时插件，启动 ``RuntimePluginHost`` 的文件轮询 watcher，
循环执行「热更新 plugin.py → 状态文件停用 / 启用 → 定期手动 reload」并逐轮校验
extension 值与插件状态，汇总耗时、轮次、重载次数、残留 generation 模块数、
watcher 线程数与内存峰值。默认自动创建并清理临时目录，不触碰工作区数据。

用法::

    python scripts/plugin_runtime_watch_soak.py --duration 60 --interval 0.05 --json
    python scripts/plugin_runtime_watch_soak.py --cycles 100 --interval 0.02 --dir /tmp/soak

退出码：0 = 全部通过；1 = 存在失败 / 残留线程 / 模块泄漏 / 清理失败。
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ID = "soak_plugin"
WATCHER_THREAD_NAME = "xadmin-plugin-runtime-watcher"
MODULE_PREFIX = "_xadmin_runtime_plugin_"


def _ensure_sys_path() -> None:
    """把仓库根与工作区成员源码目录加入 ``sys.path``（容器内不依赖外部 PYTHONPATH）."""

    candidates = [REPO_ROOT, *sorted((REPO_ROOT / "packages").glob("*"))]
    for path in reversed(candidates):
        text = str(path)
        if path.is_dir() and text not in sys.path:
            sys.path.insert(0, text)


def _configure_environment(root: Path) -> None:
    """在导入 Django 前固定环境变量，避免服务端启动期自动拉起全局 watcher."""

    os.environ["XADMIN_PLUGIN_RUNTIME_WATCH"] = "0"
    os.environ["XADMIN_PLUGIN_RUNTIME_DIR"] = str(root)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")


def _setup_django() -> None:
    _ensure_sys_path()
    import django

    django.setup()


def _plugin_source(value: str) -> str:
    """生成最小运行时插件入口（注册一个 ``core.search.provider`` 搜索贡献）."""

    return (
        "\n".join(
            [
                f"VALUE = {value!r}",
                "",
                "def register(ctx):",
                "    ctx.register_extension(",
                "        'core.search.provider',",
                "        f'{ctx.package_id}.search',",
                "        lambda query, context=None: [{'value': f'{VALUE}:{query}'}],",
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


def _write_plugin_source(root: Path, plugin_dir: Path, value: str) -> None:
    """原子替换 ``plugin.py``，避免轮询线程读到写了一半的文件."""

    tmp = root / ".soak-plugin.tmp"
    tmp.write_text(_plugin_source(value), encoding="utf-8")
    os.replace(tmp, plugin_dir / "plugin.py")


def _write_manifest(plugin_dir: Path) -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "schemaVersion": 2,
        "id": PLUGIN_ID,
        "name": "Soak Plugin",
        "version": "1.0.0",
        "kind": "third-party",
        "permissions": ["service.register", "extension.register", "event.subscribe", "capability.register"],
    }
    (plugin_dir / "xadmin.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _prepare_root(root: Path) -> Path:
    from devtools.services.plugin_runtime_store import write_state

    plugin_dir = root / PLUGIN_ID
    _write_manifest(plugin_dir)
    _write_plugin_source(root, plugin_dir, "v0")
    write_state(root, [PLUGIN_ID])
    return plugin_dir


def _search_values(host: Any, query: str = "q") -> list[str]:
    """读取 ``core.search.provider`` 扩展点当前返回值（无贡献时为空列表）."""

    report = host.manager.extension_registry.call("core.search.provider", query)
    values: list[str] = []
    for batch in report.results:
        for item in batch:
            if isinstance(item, dict):
                values.append(str(item.get("value", "")))
    return values


def _wait_until(predicate: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def _wait_value(host: Any, version: str, timeout: float) -> bool:
    return _wait_until(lambda: _search_values(host) == [f"{version}:q"], timeout)


def _module_count() -> int:
    return sum(1 for name in sys.modules if name.startswith(MODULE_PREFIX))


def _watcher_thread_count() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name == WATCHER_THREAD_NAME and thread.is_alive())


def _peak_memory_mb() -> float:
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS 的 ru_maxrss 单位是字节，Linux 是 KiB
    peak = raw / (1024 * 1024) if sys.platform == "darwin" else raw / 1024
    return round(float(peak), 2)


def _record_failure(stats: dict[str, Any], cycle: int, reason: str) -> None:
    stats["failures"] = int(stats["failures"]) + 1
    samples: list[str] = stats["failure_samples"]
    if len(samples) < 10:
        samples.append(f"cycle {cycle}: {reason}")


def _state_is(host: Any, state: str) -> bool:
    status = host.manager.get(PLUGIN_ID)
    return status is not None and str(status.state) == state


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
    if not _wait_value(host, version, timeout):
        _record_failure(stats, cycle, f"热更新未生效：expected={version} actual={_search_values(host)}")
        return False
    after = host.manager.get(PLUGIN_ID)
    if after is None or str(after.state) != "enabled":
        _record_failure(stats, cycle, f"热更新后状态异常：{getattr(after, 'state', None)}")
        return False
    stats["reloads"] = int(stats["reloads"]) + max(0, int(after.restart_count) - restarts_before)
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
    }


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


def _cleanup_root(root: Path, remove_root: bool) -> bool:
    from devtools.services.plugin_runtime_store import state_file

    try:
        if remove_root:
            shutil.rmtree(root)
        else:
            plugin_dir = root / PLUGIN_ID
            if plugin_dir.exists():
                shutil.rmtree(plugin_dir)
            for path in (state_file(root), root / ".soak-plugin.tmp"):
                if path.exists():
                    path.unlink()
    except OSError:
        return False
    return True


def _resolve_root(raw: str) -> tuple[Path, bool]:
    if not raw:
        return Path(tempfile.mkdtemp(prefix="xadmin-plugin-soak-")), True
    root = Path(raw).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError(f"--dir 不是目录：{root}")
    created = not root.exists()
    root.mkdir(parents=True, exist_ok=True)
    return root, created


def _empty_result(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "root": str(root),
        "duration": args.duration,
        "interval": args.interval,
        "cycles_limit": args.cycles,
        "cleanup": False,
    }
    result.update(_new_stats())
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
        f"failures={result['failures']} elapsed={result['elapsed']}s "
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
    parser.add_argument("--json", action="store_true", help="仅向 stdout 输出 JSON 结果")
    parser.add_argument("--tracemalloc", action="store_true", help="附加 tracemalloc 内存峰值统计（有开销）")
    return parser


def _parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.interval <= 0:
        parser.error("--interval 必须为正数")
    if args.duration < 0 or args.cycles < 0:
        parser.error("--duration / --cycles 不能为负数")
    if args.duration == 0 and args.cycles == 0:
        parser.error("--duration 与 --cycles 不能同时为 0")
    return parser, args


def main(argv: list[str] | None = None) -> int:
    parser, args = _parse_args(argv)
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
