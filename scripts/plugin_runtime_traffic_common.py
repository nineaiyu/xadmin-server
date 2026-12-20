#!/usr/bin/env python
"""运行时插件「watcher + 真实 HTTP 流量同进程」浸泡脚本的共享辅助.

提供临时运行时插件生成、宿主环境构造、HTTP 请求 / 并发压测、宿主进程生命周期与
日志扫描等纯辅助函数；只依赖标准库，供 ``plugin_runtime_traffic_soak.py`` 复用。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ID = "soak_traffic_plugin"
PING_PATH = f"/api/xadmin-ext/{PLUGIN_ID}/ping"
SEARCH_POINT = "core.search.provider"
MENU_PROVIDER_POINT = "core.menu.provider"
SENSITIVE_EXTENSION_POINTS_ENV = "XADMIN_ENABLED_SENSITIVE_EXTENSION_POINTS"
CONFIG_OVERRIDES_ENV = "XADMIN_CONFIG_OVERRIDES"
STATE_FILENAME = ".runtime-state.json"
HOT_TMP_FILENAME = ".traffic-hot.tmp"
LOG_FILENAME = ".traffic-host.log"
ERROR_MARKERS = (
    "Traceback (most recent call last)",
    "ERROR",
    "CRITICAL",
    "Exception in thread",
    "Unhandled exception",
    "Internal Server Error",
)
#: watcher / 插件热重载的真实失败短语：须同时命中告警级别才判失败，普通 info 日志不触发
WATCHER_MARKERS = (
    "运行时插件热重载失败",
    "运行时插件热重载轮询失败",
    "运行时插件热加载宿主启动失败",
    "运行时插件同步失败",
    "运行时插件激活失败",
    "运行时插件激活回调失败",
    "权限代次变化后重载插件失败",
    "watchdog 初始化失败",
    "停止 watchdog 观察者失败",
    "等待 watchdog 观察者退出失败",
)
#: 宿主日志告警级别特征：console / main 格式 `[<uuid> WARN]`、verbose `[<uuid> WARNING]`、JSON `"level": "WARNING"`
_ALERT_LEVEL_RE = re.compile(
    r"(?:\[[^\]\n]*\b(?:WARN(?:ING)?|ERRO(?:R)?|CRIT(?:ICAL)?)\b[^\]\n]*\]|"
    r'"level"\s*:\s*"(?:WARNING|WARN|ERROR|ERRO|CRITICAL|CRIT)")'
)


def plugin_source(value: str) -> str:
    """生成 inprocess 插件入口：路由 + 搜索扩展点贡献 + 菜单贡献，版本值可热更新。"""

    return (
        "\n".join(
            [
                f"PACKAGE_ID = {PLUGIN_ID!r}",
                f"VALUE = {value!r}",
                "",
                "from django.http import JsonResponse",
                "",
                "def _ping(request):",
                "    return JsonResponse({'ok': True, 'value': VALUE, 'plugin': PACKAGE_ID})",
                "",
                "def _search(query, context=None):",
                "    return [{'title': 'Soak Traffic', 'value': f'{VALUE}:{query}', 'source': PACKAGE_ID}]",
                "",
                "def register(ctx):",
                "    ctx.register_route(",
                f"        r'^{PING_PATH}$', _ping, methods=['GET'], name='soak-ping', replace=True",
                "    )",
                f"    ctx.register_extension({SEARCH_POINT!r}, f'{{ctx.package_id}}.search', _search, priority=0, replace=True)",
                "    ctx.register_menu(",
                "        {'name': 'soak-traffic', 'path': '/soak-traffic', 'meta': {'title': 'Soak Traffic'}},",
                "        contribution_id=f'{ctx.package_id}.menu',",
                "        replace=True,",
                "    )",
                "",
                "def on_enable(ctx):",
                "    pass",
            ]
        )
        + "\n"
    )


def manifest_data() -> dict[str, Any]:
    """最小运行时插件清单（inprocess 沙箱 + 路由 / 扩展 / 事件权限）。"""

    return {
        "schemaVersion": 2,
        "id": PLUGIN_ID,
        "name": "Soak Traffic Plugin",
        "version": "1.0.0",
        "kind": "third-party",
        "permissions": ["route.register", "extension.register", "event.subscribe"],
        "sandbox": {"mode": "inprocess", "timeoutMs": 5000, "maxConcurrency": 4},
        "backend": {"apps": []},
    }


def prepare_root(root: Path) -> Path:
    """写入插件清单 / 入口与文件状态（启用该插件），返回插件目录。"""

    plugin_dir = root / PLUGIN_ID
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "xadmin.json").write_text(json.dumps(manifest_data(), ensure_ascii=False), encoding="utf-8")
    (plugin_dir / "plugin.py").write_text(plugin_source("v0"), encoding="utf-8")
    (root / STATE_FILENAME).write_text(json.dumps({"enabled": [PLUGIN_ID]}), encoding="utf-8")
    return plugin_dir


def write_version(root: Path, plugin_dir: Path, value: str) -> None:
    """原子替换插件入口（临时文件放根目录，不改变插件目录快照之外的路径）。"""

    tmp = root / HOT_TMP_FILENAME
    tmp.write_text(plugin_source(value), encoding="utf-8")
    os.replace(tmp, plugin_dir / "plugin.py")


def default_overrides() -> dict[str, Any]:
    """宿主进程默认配置覆盖：非 DEBUG 单进程 WSGI + 本地测试栈只读依赖。"""

    return {
        "DEBUG": False,
        "LOG_LEVEL": "WARNING",
        "DB_HOST": "127.0.0.1",
        "DB_PORT": 55433,
        "DB_USER": "server",
        "DB_PASSWORD": "pgtest",
        "DB_DATABASE": "xadmin_realtest",
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": 56379,
        "REDIS_PASSWORD": "",
    }


def build_env(root: Path, extra_overrides: dict[str, Any] | None = None) -> dict[str, str]:
    """构造宿主进程环境：注入运行时根 / web 角色 / 文件状态后端与配置覆盖。"""

    env = os.environ.copy()
    env["XADMIN_PLUGIN_RUNTIME_DIR"] = str(root)
    env["XADMIN_PROCESS_ROLE"] = "web"
    env["XADMIN_PLUGIN_RUNTIME_WATCH"] = "1"
    env["XADMIN_PLUGIN_RUNTIME_WATCH_JITTER"] = "0"
    env["XADMIN_PLUGIN_RUNTIME_STATE_BACKEND"] = "file"
    # 本地压测脚本显式关闭严格安全与路由登录校验（模拟 dev 环境；生产不得照搬）
    env["XADMIN_PLUGIN_STRICT_SECURITY"] = "0"
    env["XADMIN_DEV_MODE"] = "1"
    env["XADMIN_RUNTIME_ROUTE_AUTH"] = "0"
    # soak 插件是注册菜单的第三方 inprocess 插件：压测宿主显式开启菜单提供点（不削弱生产默认策略）
    enabled_points = [item for item in env.get(SENSITIVE_EXTENSION_POINTS_ENV, "").replace(",", " ").split() if item]
    if MENU_PROVIDER_POINT not in enabled_points:
        enabled_points.append(MENU_PROVIDER_POINT)
    env[SENSITIVE_EXTENSION_POINTS_ENV] = " ".join(enabled_points)
    env["PYTHONUNBUFFERED"] = "1"
    overrides = default_overrides()
    raw = env.get(CONFIG_OVERRIDES_ENV, "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            overrides.update(parsed)
    if extra_overrides:
        overrides.update(extra_overrides)
    env[CONFIG_OVERRIDES_ENV] = json.dumps(overrides, ensure_ascii=False)
    return env


def pick_port(preferred: int) -> int:
    """优先使用指定端口，被占用时回退到系统分配的空闲端口。"""

    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
            except OSError:
                continue
            return int(sock.getsockname()[1])
    raise RuntimeError("无法获取可用的本地监听端口")


def port_is_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def http_get(url: str, timeout: float = 2.0) -> tuple[int, bytes, float]:
    """单次 GET：返回 (状态码, 响应体, 耗时 ms)；HTTP 错误码按响应返回，网络异常抛出。"""

    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read()
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        body = exc.read()
        status = int(exc.code)
    return status, body, (time.perf_counter() - started) * 1000.0


def probe_value(url: str, timeout: float = 2.0) -> tuple[int, str]:
    """请求插件路由并解析 JSON 中的 ``value``（非 200 / 非 JSON 返回空串）。"""

    status, body, _latency = http_get(url, timeout=timeout)
    if status != 200:
        return status, ""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, ""
    return status, str(data.get("value", "")) if isinstance(data, dict) else ""


def log_tail(path: Path, limit: int = 2000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def wait_ready(url: str, process: subprocess.Popen[bytes], log_path: Path, timeout: float) -> float:
    """等待宿主就绪且插件路由返回初始版本值，返回启动耗时 ms。"""

    started = time.monotonic()
    deadline = started + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"宿主进程提前退出 code={process.returncode} log={log_tail(log_path)}")
        try:
            status, value = probe_value(url, timeout=1.0)
            if status == 200 and value == "v0":
                return round((time.monotonic() - started) * 1000.0, 2)
            last_error = f"status={status} value={value!r}"
        except Exception as exc:  # noqa: BLE001 启动期连接未就绪属于预期，继续重试直到超时
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.05)
    raise RuntimeError(f"宿主在 {timeout}s 内未就绪（{last_error}） log={log_tail(log_path)}")


class KeepAliveClient:
    """单线程复用的 HTTP/1.1 长连接客户端（避免高频短连接耗尽本地临时端口）."""

    def __init__(self, url: str) -> None:
        parsed = urllib.parse.urlsplit(url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 80
        self.path = parsed.path or "/"
        self._conn: http.client.HTTPConnection | None = None

    def _connection(self, timeout: float) -> http.client.HTTPConnection:
        if self._conn is None:
            self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        else:
            self._conn.timeout = timeout
            if self._conn.sock is not None:
                self._conn.sock.settimeout(timeout)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def get(self, timeout: float) -> tuple[int, bytes, float]:
        for attempt in (0, 1):
            reused = self._conn is not None and self._conn.sock is not None
            conn = self._connection(timeout)
            started = time.perf_counter()
            try:
                conn.request("GET", self.path, headers={"Connection": "keep-alive"})
                response = conn.getresponse()
                body = response.read()
                status = int(response.status)
                if response.will_close:
                    self.close()
                return status, body, (time.perf_counter() - started) * 1000.0
            except Exception:  # noqa: BLE001 长连接被服务端关闭时统一重建并重试一次
                self.close()
                if attempt == 0 and reused:
                    continue
                raise
        raise RuntimeError("unreachable")  # pragma: no cover - 循环内必返回或抛出


def _load_worker(url: str, stop: threading.Event, timeout: float, stats: dict[str, Any], lock: threading.Lock) -> None:
    client = KeepAliveClient(url)
    try:
        while not stop.is_set():
            started_at = time.monotonic()
            try:
                status, _body, latency = client.get(timeout=timeout)
            except Exception as exc:  # noqa: BLE001 压测单请求异常统一计入连接失败
                with lock:
                    stats["connection_errors"] += 1
                    stats["records"].append((started_at, 0))
                    if len(stats["error_samples"]) < 10:
                        stats["error_samples"].append(f"{type(exc).__name__}: {exc}")
                time.sleep(0.01)
                continue
            with lock:
                stats["responses"] += 1
                stats["latencies"].append(latency)
                stats["records"].append((started_at, int(status)))
                key = str(status)
                stats["status_counts"][key] = int(stats["status_counts"].get(key, 0)) + 1
    finally:
        client.close()


def start_load(
    url: str, threads: int, timeout: float
) -> tuple[dict[str, Any], threading.Event, list[threading.Thread]]:
    stats: dict[str, Any] = {
        "responses": 0,
        "connection_errors": 0,
        "latencies": [],
        "status_counts": {},
        "records": [],
        "error_samples": [],
    }
    lock = threading.Lock()
    stop = threading.Event()
    workers = [
        threading.Thread(target=_load_worker, args=(url, stop, timeout, stats, lock), daemon=True)
        for _ in range(threads)
    ]
    for worker in workers:
        worker.start()
    return stats, stop, workers


def stop_load(stop: threading.Event, workers: list[threading.Thread]) -> None:
    stop.set()
    for worker in workers:
        worker.join(timeout=5.0)


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return round(float(ordered[index]), 3)


def summarize_load(stats: dict[str, Any], reload_window: tuple[float, float] | None = None) -> dict[str, Any]:
    """把压测原始统计收敛为 JSON 友好摘要（总数 / 成功 / 错误 / 延迟分位）.

    ``reload_window`` 为热更新写入 → 收敛完成的单调时钟区间：区间内的非 200 响应
    单独计入 ``reload_window_errors``（路由切换窗口），区间外仍计入 ``outside_errors``。
    """

    latencies = [float(item) for item in stats["latencies"]]
    status_counts = {str(key): int(value) for key, value in stats["status_counts"].items()}
    records = [(float(ts), int(status)) for ts, status in stats["records"]]
    responses = int(stats["responses"])
    connection_errors = int(stats["connection_errors"])
    ok_count = int(status_counts.get("200", 0))
    server_errors = sum(int(value) for key, value in status_counts.items() if key.startswith("5"))
    client_errors = sum(int(value) for key, value in status_counts.items() if key.startswith("4"))
    window_start, window_end = reload_window if reload_window else (None, None)

    def _in_window(moment: float) -> bool:
        return window_start is not None and window_end is not None and window_start <= moment <= window_end

    window_errors = sum(1 for moment, status in records if status != 200 and _in_window(moment))
    outside_errors = sum(1 for moment, status in records if status != 200 and not _in_window(moment))
    return {
        "requests_total": responses + connection_errors,
        "requests_ok": ok_count,
        "requests_failed": responses + connection_errors - ok_count,
        "connection_errors": connection_errors,
        "server_errors": server_errors,
        "client_errors": client_errors,
        "reload_window_errors": window_errors,
        "outside_errors": outside_errors,
        "status_counts": status_counts,
        "error_samples": list(stats["error_samples"]),
        "latency_ms": {
            "avg": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
            "p50": percentile(latencies, 0.5),
            "p95": percentile(latencies, 0.95),
            "p99": percentile(latencies, 0.99),
            "max": round(max(latencies), 3) if latencies else 0.0,
        },
    }


def start_server(port: int, env: dict[str, str], log_path: Path) -> subprocess.Popen[bytes]:
    """启动真实宿主进程（单进程 runserver，独立进程组便于整体终止）。"""

    command = [sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"]
    with open(log_path, "wb") as handle:
        return subprocess.Popen(
            command,
            cwd=str(REPO_ROOT),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def terminate_process(process: subprocess.Popen[bytes]) -> dict[str, Any]:
    """终止宿主进程组并等待退出（先 SIGTERM，超时再 SIGKILL）。"""

    if process.poll() is None:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except OSError:
            process.terminate()
    try:
        process.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except OSError:
            process.kill()
        process.wait(timeout=5.0)
    return {"exit_code": process.returncode, "terminated": process.poll() is not None}


def wait_port_released(port: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not port_is_open(port):
            return True
        time.sleep(0.05)
    return not port_is_open(port)


def is_watcher_failure_line(line: str) -> bool:
    """仅把「告警 / 错误级别 + watcher 失败短语」的日志行判为 watcher 异常。

    宿主普通 info 日志即使含「运行时插件」字样（如启动 / 热更新摘要）也不计入失败。
    """

    if not _ALERT_LEVEL_RE.search(line):
        return False
    return any(marker in line for marker in WATCHER_MARKERS)


def scan_log(path: Path) -> tuple[list[str], list[str]]:
    """扫描宿主日志中的错误行与 watcher 失败告警行（最多各保留 10 条样本）。"""

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []
    errors: list[str] = []
    watcher_lines: list[str] = []
    for line in text.splitlines():
        if any(marker in line for marker in ERROR_MARKERS) and len(errors) < 10:
            errors.append(line.strip()[:300])
        if is_watcher_failure_line(line) and len(watcher_lines) < 10:
            watcher_lines.append(line.strip()[:300])
    return errors, watcher_lines
