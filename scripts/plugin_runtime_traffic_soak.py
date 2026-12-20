#!/usr/bin/env python
"""运行时插件 watcher 与真实 HTTP 流量同进程浸泡验证.

在临时运行时根目录放置一个 inprocess 插件（注册 ``route.register`` 路由
``GET /api/xadmin-ext/soak_traffic_plugin/ping``、``core.search.provider`` 扩展贡献与菜单贡献），以
``XADMIN_PROCESS_ROLE=web`` 启动真实宿主进程
``python manage.py runserver 127.0.0.1:<port> --noreload``（由
``DevtoolsConfig.ready → maybe_start_runtime_watch`` 拉起 watcher），在持续并发 HTTP
流量期间修改 ``plugin.py`` 版本值，验证 watcher 与业务同进程下的稳定性与热更新收敛：

- 统计总请求数 / 成功数 / 4xx / 5xx / 连接异常 / p50 / p95 / p99 延迟；
- 记录热更新收敛耗时（写文件 → 请求返回新版本值）与收敛期探测状态；
- 扫描宿主进程日志中的未捕获异常与 watcher 失败（只计告警 / 错误级别 + 精确失败短语）；
- 结束后终止进程组、确认端口释放并清理临时目录。

注意：本脚本以 dev 放宽模式启动宿主（`XADMIN_PLUGIN_STRICT_SECURITY=0` /
`XADMIN_DEV_MODE=1` / `XADMIN_RUNTIME_ROUTE_AUTH=0`），验证的是 watcher + 并发流量 + 热更新
收敛，**不代表严格模式或路由鉴权开启时的行为，生产不得照搬**。

默认通过 ``XADMIN_CONFIG_OVERRIDES`` 把宿主指向本地测试栈（PG 127.0.0.1:55433 /
Redis 127.0.0.1:56379，只读查询不写业务数据）并把插件状态后端固定为 ``file``；
可用 ``--config-overrides`` 覆盖。不修改开发栈容器与数据。

用法::

    python scripts/plugin_runtime_traffic_soak.py --duration 20 --threads 6 --json

退出码：0 = 全部通过；1 = 存在失败 / 5xx / 日志异常 / 进程或端口残留 / 清理失败。
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path
from typing import Any

from plugin_runtime_traffic_common import (
    HOT_TMP_FILENAME,
    LOG_FILENAME,
    PING_PATH,
    PLUGIN_ID,
    STATE_FILENAME,
    build_env,
    pick_port,
    prepare_root,
    probe_value,
    scan_log,
    start_load,
    start_server,
    stop_load,
    summarize_load,
    terminate_process,
    wait_port_released,
    wait_ready,
    write_version,
)


def wait_convergence(url: str, root: Path, plugin_dir: Path, timeout: float) -> dict[str, Any]:
    """写入新版本值并轮询路由，直到返回新版本（记录收敛耗时与探测状态）。"""

    write_version(root, plugin_dir, "v1")
    started = time.monotonic()
    deadline = started + timeout
    probe_statuses: dict[str, int] = {}
    value = ""
    while time.monotonic() < deadline:
        try:
            status, value = probe_value(url, timeout=2.0)
            key = str(status)
            probe_statuses[key] = int(probe_statuses.get(key, 0)) + 1
        except Exception as exc:  # noqa: BLE001 收敛探测异常计入状态，继续轮询直到超时
            key = f"error:{type(exc).__name__}"
            probe_statuses[key] = int(probe_statuses.get(key, 0)) + 1
            value = ""
        if value == "v1":
            finished = time.monotonic()
            return {
                "converged": True,
                "ms": round((finished - started) * 1000.0, 2),
                "probe_statuses": probe_statuses,
                "window": (started, finished),
            }
        time.sleep(0.02)
    finished = time.monotonic()
    return {
        "converged": False,
        "ms": round((finished - started) * 1000.0, 2),
        "probe_statuses": probe_statuses,
        "last_value": value,
        "window": (started, finished),
    }


def _new_stats() -> dict[str, Any]:
    return {
        "plugin_id": PLUGIN_ID,
        "port": 0,
        "threads": 0,
        "request_timeout": 0.0,
        "convergence_timeout": 0.0,
        "startup_ms": 0.0,
        "requests_total": 0,
        "requests_ok": 0,
        "requests_failed": 0,
        "connection_errors": 0,
        "server_errors": 0,
        "client_errors": 0,
        "reload_window_errors": 0,
        "outside_errors": 0,
        "status_counts": {},
        "error_samples": [],
        "latency_ms": {},
        "reload_converged": False,
        "reload_convergence_ms": 0.0,
        "reload_probe_statuses": {},
        "host_log_errors": [],
        "watcher_log_lines": [],
        "process_exit_code": None,
        "port_released": False,
        "failures": 0,
        "failure_samples": [],
    }


def _record_failure(stats: dict[str, Any], reason: str) -> None:
    stats["failures"] = int(stats["failures"]) + 1
    samples: list[str] = stats["failure_samples"]
    if len(samples) < 10:
        samples.append(reason)


def _drive_traffic(
    url: str,
    root: Path,
    plugin_dir: Path,
    args: argparse.Namespace,
    stats: dict[str, Any],
) -> None:
    load_stats, stop, workers = start_load(url, args.threads, args.request_timeout)
    window: tuple[float, float] | None = None
    try:
        hot_at = max(0.2, args.duration * 0.35)
        started = time.monotonic()
        while time.monotonic() - started < hot_at:
            time.sleep(min(0.05, max(0.005, args.interval)))
        convergence = wait_convergence(url, root, plugin_dir, args.convergence_timeout)
        window = convergence.pop("window", None)
        stats["reload_converged"] = bool(convergence["converged"])
        stats["reload_convergence_ms"] = float(convergence["ms"])
        stats["reload_probe_statuses"] = convergence["probe_statuses"]
        if not convergence["converged"]:
            _record_failure(stats, f"热更新未收敛：{convergence}")
        while time.monotonic() - started < args.duration:
            time.sleep(min(0.05, max(0.005, args.interval)))
    finally:
        stop_load(stop, workers)
    stats.update(summarize_load(load_stats, window))


def _run_soak(root: Path, plugin_dir: Path, args: argparse.Namespace, stats: dict[str, Any]) -> None:
    port = pick_port(args.port)
    stats["port"] = port
    url = f"http://127.0.0.1:{port}{PING_PATH}"
    log_path = root / LOG_FILENAME
    env = build_env(root, args.overrides)
    process = start_server(port, env, log_path)
    try:
        stats["startup_ms"] = wait_ready(url, process, log_path, args.startup_timeout)
        _drive_traffic(url, root, plugin_dir, args, stats)
    finally:
        termination = terminate_process(process)
        stats["process_exit_code"] = termination["exit_code"]
        stats["port_released"] = wait_port_released(port)
        errors, watcher_lines = scan_log(log_path)
        stats["host_log_errors"] = errors
        stats["watcher_log_lines"] = watcher_lines
    if not stats["port_released"]:
        _record_failure(stats, f"端口未释放：{port}")
    if stats["process_exit_code"] is None:
        _record_failure(stats, "宿主进程未正常退出")


def _cleanup(root: Path, remove_root: bool) -> bool:
    try:
        if remove_root:
            shutil.rmtree(root)
        else:
            plugin_dir = root / PLUGIN_ID
            if plugin_dir.exists():
                shutil.rmtree(plugin_dir)
            for name in (STATE_FILENAME, HOT_TMP_FILENAME, LOG_FILENAME):
                path = root / name
                if path.exists():
                    path.unlink()
    except OSError:
        return False
    return True


def _is_ok(result: dict[str, Any]) -> bool:
    if int(result.get("failures", 0)) > 0:
        return False
    if int(result.get("requests_ok", 0)) <= 0:
        return False
    if int(result.get("server_errors", 0)) > 0 or int(result.get("connection_errors", 0)) > 0:
        return False
    if int(result.get("outside_errors", 0)) > 0:
        return False
    if not result.get("reload_converged"):
        return False
    if result.get("host_log_errors") or result.get("watcher_log_lines"):
        return False
    if not result.get("port_released"):
        return False
    if result.get("process_exit_code") is None:
        return False
    return bool(result.get("cleanup"))


def _emit(result: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    latency = result.get("latency_ms") or {}
    print(
        "plugin runtime traffic soak: "
        f"ok={result['ok']} port={result['port']} startup_ms={result['startup_ms']} "
        f"requests={result['requests_total']} ok={result['requests_ok']} failed={result['requests_failed']} "
        f"5xx={result['server_errors']} 4xx={result['client_errors']} conn_err={result['connection_errors']} "
        f"reload_window_err={result['reload_window_errors']} outside_err={result['outside_errors']} "
        f"p50={latency.get('p50')}ms p95={latency.get('p95')}ms p99={latency.get('p99')}ms "
        f"reload_converged={result['reload_converged']} reload_ms={result['reload_convergence_ms']} "
        f"log_errors={len(result.get('host_log_errors') or [])} "
        f"watcher_lines={len(result.get('watcher_log_lines') or [])} "
        f"port_released={result['port_released']} cleanup={result['cleanup']} elapsed={result['elapsed']}s"
    )
    for sample in result.get("failure_samples") or []:
        print(f"  - {sample}")
    for line in result.get("host_log_errors") or []:
        print(f"  ! {line}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="运行时插件 watcher + 真实 HTTP 流量同进程浸泡验证")
    parser.add_argument("--dir", default="", help="运行时根目录（默认自动创建临时目录并在结束后清理）")
    parser.add_argument("--port", type=int, default=18993, help="宿主监听端口（默认 18993，占用时自动改用空闲端口）")
    parser.add_argument("--duration", type=float, default=20.0, help="并发流量持续秒数（默认 20）")
    parser.add_argument("--threads", type=int, default=6, help="并发请求线程数（默认 6）")
    parser.add_argument("--interval", type=float, default=0.05, help="主线程采样间隔秒（默认 0.05）")
    parser.add_argument("--request-timeout", type=float, default=2.0, help="单请求超时秒（默认 2.0）")
    parser.add_argument("--startup-timeout", type=float, default=60.0, help="宿主启动就绪超时秒（默认 60）")
    parser.add_argument("--convergence-timeout", type=float, default=10.0, help="热更新收敛超时秒（默认 10）")
    parser.add_argument(
        "--config-overrides",
        default="{}",
        help="追加到 XADMIN_CONFIG_OVERRIDES 的 JSON 对象（覆盖宿主 DB / Redis 等配置）",
    )
    parser.add_argument("--json", action="store_true", help="仅向 stdout 输出 JSON 结果")
    return parser


def _parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.port < 0 or args.port > 65535:
        parser.error("--port 必须在 0~65535 之间")
    if args.duration <= 0:
        parser.error("--duration 必须为正数")
    if args.threads < 1 or args.threads > 64:
        parser.error("--threads 必须在 1~64 之间")
    if args.interval <= 0 or args.request_timeout <= 0:
        parser.error("--interval / --request-timeout 必须为正数")
    if args.startup_timeout <= 0 or args.convergence_timeout <= 0:
        parser.error("--startup-timeout / --convergence-timeout 必须为正数")
    try:
        overrides = json.loads(args.config_overrides)
    except (TypeError, ValueError) as exc:
        parser.error(f"--config-overrides 不是合法 JSON：{exc}")
    if not isinstance(overrides, dict):
        parser.error("--config-overrides 必须是 JSON 对象")
    args.overrides = overrides
    return parser, args


def _resolve_root(raw: str) -> tuple[Path, bool]:
    if not raw:
        import tempfile

        return Path(tempfile.mkdtemp(prefix="xadmin-plugin-traffic-")), True
    root = Path(raw).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError(f"--dir 不是目录：{root}")
    created = not root.exists()
    root.mkdir(parents=True, exist_ok=True)
    return root, created


def main(argv: list[str] | None = None) -> int:
    parser, args = _parse_args(argv)
    started = time.monotonic()
    try:
        root, remove_root = _resolve_root(args.dir)
    except ValueError as exc:
        parser.error(str(exc))
    result: dict[str, Any] = {"ok": False, "root": str(root), "duration": args.duration, "cleanup": False}
    result.update(_new_stats())
    result["threads"] = args.threads
    result["request_timeout"] = args.request_timeout
    result["convergence_timeout"] = args.convergence_timeout
    try:
        plugin_dir = prepare_root(root)
        _run_soak(root, plugin_dir, args, result)
        if result["host_log_errors"]:
            _record_failure(result, f"宿主日志存在错误行：{result['host_log_errors'][0]}")
        if result["watcher_log_lines"]:
            _record_failure(result, f"宿主日志存在 watcher 相关行：{result['watcher_log_lines'][0]}")
    except Exception as exc:  # noqa: BLE001 脚本顶层边界：统一收敛为失败结果与退出码
        _record_failure(result, f"fatal: {type(exc).__name__}: {exc}")
    finally:
        result["cleanup"] = _cleanup(root, remove_root)
    result["elapsed"] = round(time.monotonic() - started, 3)
    result["ok"] = _is_ok(result)
    _emit(result, args.json)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
